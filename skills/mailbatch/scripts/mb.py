#!/usr/bin/env python3
"""mb — mailbatch CLI. Token-lean batch email engine. Python 3.9+, stdlib only.

Typical flow (least-token):
  mb init && mb ingest list.md && mb estimate && mb plan && mb render && mb preview
  mb send --transport smtp --yes
"""
import argparse
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mbcore import __version__, batching, crush, estimate as est, ingest, personalize, sender, template, transports
from mbcore.message import build_message, load_template, render_row
from mbcore.store import Store
from mbcore.util import emit, est_tokens, load_json, resolve_dir, save_json

DEFAULT_CAMPAIGN = {
    "name": "my-campaign",
    "from": "",
    "reply_to": "",
    "template": "template.md",
    "vars": {"sender_name": ""},
    "brief": {"goal": "", "tone": "friendly, concise", "constraints": ["no placeholders", "no false claims"], "example": ""},
    "attachments": [],
    "compliance": {
        "type": "outreach",
        "require_unsubscribe": True,
        "unsubscribe_mailto": "",
        "unsubscribe_url": "",
        "postal_address": "",
    },
    "send": {"transport": "smtp", "workers": 4, "rate_per_min": 60, "daily_cap": 0, "jitter": 0.5, "max_attempts": 3},
    "batch_size": 50,
}

STARTER_TEMPLATE = """---
subjects:
  - Quick question, {{first_name|there}}
  - {{first_name|there}}, a thought about {{company|your team}}
---
[[Hi|Hello|Hey]] {{first_name|there}},

{{#if snippet}}{{snippet}}

{{/if}}I'm {{sender_name}} and I wanted to reach out about ...

Would a short call this week make sense?

Best,
{{sender_name}}
"""


# ------------------------------------------------------------------ helpers
def ctx_open(args):
    wd = resolve_dir(args.dir)
    os.environ["MB_DIR"] = wd
    store = Store(wd)
    campaign = load_json(os.path.join(wd, "campaign.json"), {}) or {}
    return wd, store, campaign


def tpl_path(wd, campaign):
    p = campaign.get("template", "template.md")
    return p if os.path.isabs(p) else os.path.join(wd, p)


def parse_batches(spec):
    if not spec or spec == "all":
        return None
    out = []
    for part in str(spec).split(","):
        if "-" in part:
            a, b = part.split("-")
            out += list(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return out


# ----------------------------------------------------------------- commands
def cmd_init(a):
    wd = resolve_dir(a.dir)
    os.makedirs(os.path.join(wd, "work"), exist_ok=True)
    cp = os.path.join(wd, "campaign.json")
    if not os.path.exists(cp):
        save_json(cp, DEFAULT_CAMPAIGN)
    tp = os.path.join(wd, "template.md")
    if not os.path.exists(tp):
        with open(tp, "w", encoding="utf-8") as f:
            f.write(STARTER_TEMPLATE)
    with open(os.path.join(wd, ".gitignore"), "w") as f:
        f.write("*\n")  # recipient data must never be committed
    Store(wd).close()
    emit("workspace: %s\nedit campaign.json (from, compliance) and template.md; then: mb ingest <file>" % wd)


def cmd_ingest(a):
    wd, store, campaign = ctx_open(a)
    fmt_total = 0
    for src in a.files:
        name, (fmt, rows) = ingest.read_input(src)
        res = ingest.load_into_store(
            store, rows, canon_gmail=a.canon_gmail, skip_role=a.skip_role,
            skip_disposable=not a.keep_disposable, fix_typos=a.fix_typos,
        )
        fmt_total += len(rows)
        emit("%s: format=%s parsed=%d added=%d dup=%d invalid=%d typo=%d skipped=%d" % (
            os.path.basename(src), fmt, len(rows), res["added"], res["duplicates"], res["invalid"], res["typos"], res["skipped"]), store)
    emit(crush.summary(store), store)


def cmd_peek(a):
    wd, store, _ = ctx_open(a)
    emit(crush.summary(store, head=a.head, tail=a.tail), store)


def cmd_retrieve(a):
    wd, store, _ = ctx_open(a)
    emit(crush.retrieve(store, a.handle, a.limit, a.offset), store)


def cmd_estimate(a):
    wd, store, campaign = ctx_open(a)
    n = store.one("SELECT COUNT(*) c FROM recipients WHERE status IN ('pending','ready')")["c"] if not a.n else a.n
    tt = 250
    tp = tpl_path(wd, campaign)
    if os.path.exists(tp):
        meta, body = load_template(tp)
        tt = est_tokens(body) + 15
    e = est.estimate(n, tt, campaign.get("batch_size", 50), a.agents, a.gmail)
    emit(est.fmt(e), store)


def cmd_check(a):
    wd, store, campaign = ctx_open(a)
    tp = tpl_path(wd, campaign)
    meta, body = load_template(tp)
    subj = " ".join(meta.get("subjects", []) if isinstance(meta.get("subjects"), list) else [meta.get("subject", "")])
    names = template.template_vars(body, subj)
    import re as _re
    risky = set(_re.findall(r"\{\{\s*([\w.]+)\s*(?:\|\s*(?:title|upper|lower|first)\s*)*\}\}", body + " " + subj))
    rows = store.q("SELECT fields, name FROM recipients WHERE status IN ('pending','ready')")
    fill = {}
    for r in rows:
        f = json.loads(r["fields"] or "{}")
        f["name"] = r["name"]
        for v in names:
            if str(f.get(v) or campaign.get("vars", {}).get(v) or "").strip():
                fill[v] = fill.get(v, 0) + 1
    n = max(len(rows), 1)
    lines = ["template vars: " + ", ".join("%s(%d%%)" % (v, round(100 * fill.get(v, 0) / n)) for v in names)]
    for v in names:
        if v in ("snippet", "unsubscribe_url", "email", "id") or v not in risky:
            continue
        if fill.get(v, 0) < len(rows):
            lines.append("  %s empty for %d recipients -> add a fallback {{%s|text}} or they are skipped at render" % (v, len(rows) - fill.get(v, 0), v))
    emit("\n".join(lines), store)


def cmd_plan(a):
    wd, store, campaign = ctx_open(a)
    bs = a.batch_size or campaign.get("batch_size", 50)
    n, nb = batching.plan(store, bs, spread=not a.no_spread)
    emit("planned %d recipients into %d batches of <=%d (domain-spread=%s)" % (n, nb, bs, not a.no_spread), store)


def cmd_render(a):
    wd, store, campaign = ctx_open(a)
    meta, body = load_template(tpl_path(wd, campaign))
    where = "status IN ('pending','ready') AND source='template'"
    args = []
    bl = parse_batches(a.batch)
    if bl:
        where += " AND batch IN (%s)" % ",".join("?" * len(bl))
        args += bl
    rows = store.q("SELECT * FROM recipients WHERE " + where, args)
    ok, miss_rows, miss_vars = 0, 0, {}
    ups, skips = [], []
    for r in rows:
        out = render_row(r, campaign, meta, body)
        if out["missing"] and not a.allow_missing:
            miss_rows += 1
            for v in out["missing"]:
                miss_vars[v] = miss_vars.get(v, 0) + 1
            skips.append(("missing: " + ",".join(sorted(out["missing"])), r["id"]))
        else:
            ups.append((out["subject"], out["body_text"], out["body_html"], out["variant"], r["id"]))
            ok += 1
    store.many("UPDATE recipients SET subject=?, body_text=?, body_html=?, variant=?, status='ready', last_error=NULL WHERE id=?", ups)
    store.many("UPDATE recipients SET status='skipped', last_error=? WHERE id=?", skips)
    msg = "rendered=%d" % ok
    if miss_rows:
        msg += " skipped_missing=%d (%s) [mb retrieve skipped]" % (miss_rows, ", ".join("%s x%d" % kv for kv in sorted(miss_vars.items())))
    emit(msg, store)


def cmd_preview(a):
    wd, store, campaign = ctx_open(a)
    if a.id:
        r = store.one("SELECT * FROM recipients WHERE id=? OR email=?", (a.id, a.id.lower()))
    else:
        r = store.one("SELECT * FROM recipients WHERE status='ready' ORDER BY rowid LIMIT 1 OFFSET ?", (a.nth,))
    if not r:
        emit("nothing rendered yet (run: mb render)", store)
        return
    m = build_message(r, campaign)
    if a.html_out and r["body_html"]:
        with open(a.html_out, "w", encoding="utf-8") as f:
            f.write(m.get_body(("html",)).get_content())
        emit("html written to " + a.html_out, store)
    emit("To: %s\nSubject: %s\nVariant: %s\n---\n%s" % (r["email"], r["subject"], r["variant"] or "-", m.get_body(("plain",)).get_content()), store)


def cmd_personalize(a):
    wd, store, campaign = ctx_open(a)
    if a.action == "export":
        path, n = personalize.export_batch(store, wd, a.batch, a.mode)
        if not path:
            emit("batch %d: nothing to personalise" % a.batch, store)
            return
        out = "b%03d.out.jsonl" % a.batch
        spec = '{"id":"<id>","snippet":"<1-2 sentences>"}' if a.mode == "snippet" else '{"id":"<id>","subject":"...","body":"..."}'
        emit("batch %d: %d rows -> %s\nwrite one JSON per line to %s: %s\nthen: mb personalize import %s --mode %s" % (
            a.batch, n, path, os.path.join(wd, "work", out), spec, os.path.join(wd, "work", out), a.mode), store)
    else:
        ok, rej = personalize.import_results(store, a.file, a.mode, a.max_snippet, a.allow_urls)
        msg = "imported=%d rejected=%d" % (ok, len(rej))
        if rej:
            msg += "\n" + "\n".join("  line %s %s: %s" % r for r in rej[:5])
            if len(rej) > 5:
                msg += "\n  ... [mb retrieve import_rejects]"
        emit(msg, store)


def cmd_send(a):
    wd, store, campaign = ctx_open(a)
    sc = campaign.get("send", {})
    tname = a.transport or sc.get("transport", "smtp")
    problems = sender.preflight(campaign, tname, a.yes)
    if problems:
        emit("REFUSING TO SEND:\n" + "\n".join("  - " + p for p in problems), store)
        sys.exit(2)
    ready = store.one("SELECT COUNT(*) c FROM recipients WHERE status='ready'")["c"]
    emit("sending via %s: %d ready, workers=%s rate=%s/min" % (tname, ready, a.workers or sc.get("workers", 4), a.rate if a.rate is not None else sc.get("rate_per_min", 60)), store)
    st = sender.run_send(
        store, campaign, tname, batches=parse_batches(a.batch),
        workers=a.workers or sc.get("workers", 4),
        rate_per_min=a.rate if a.rate is not None else sc.get("rate_per_min", 60),
        jitter=sc.get("jitter", 0.5),
        daily_cap=a.daily_cap if a.daily_cap is not None else sc.get("daily_cap", 0),
        limit=a.limit, max_attempts=sc.get("max_attempts", 3), resend_unknown=a.resend_unknown,
    )
    emit("done: sent=%(sent)d failed=%(failed)d bounced=%(bounced)d skipped=%(skipped)d in %(elapsed)ss" % st, store)
    if st["aborted"]:
        emit("ABORTED: " + st["aborted"], store)
        sys.exit(3)


def cmd_test_send(a):
    wd, store, campaign = ctx_open(a)
    r = store.one("SELECT * FROM recipients WHERE status='ready' ORDER BY rowid LIMIT 1")
    if not r:
        emit("nothing rendered (run: mb render)", store)
        return
    tname = a.transport or campaign.get("send", {}).get("transport", "smtp")
    row = dict(r)
    row["email"] = a.to
    row["subject"] = "[TEST] " + (row["subject"] or "")
    m = build_message(row, campaign)
    tr = transports.make(tname)
    try:
        mid = tr.send(m)
    finally:
        tr.close()
    emit("test sent to %s via %s (id %s)" % (a.to, tname, mid), store)


def cmd_mcp_queue(a):
    """Claim ready rows for sending through an in-agent connector (e.g. Gmail MCP)."""
    wd, store, campaign = ctx_open(a)
    if not a.draft:
        problems = sender.preflight(campaign, "gmail-connector", a.yes)
        if problems:
            emit("REFUSING TO CLAIM FOR SENDING:\n" + "\n".join("  - " + p for p in problems), store)
            sys.exit(2)
    cap = campaign.get("send", {}).get("daily_cap", 0)
    limit = a.limit
    if cap:
        limit = min(limit or 10**9, max(cap - store.sent_today(), 0))
    where, args = "status='ready'", []
    bl = parse_batches(a.batch)
    if bl:
        where += " AND batch IN (%s)" % ",".join("?" * len(bl))
        args += bl
    sql = "SELECT * FROM recipients WHERE %s ORDER BY batch, rowid" % where
    if limit:
        sql += " LIMIT %d" % limit
    rows = store.q(sql, args)
    items = []
    for r in rows:
        if store.is_suppressed(r["email"]):
            store.x("UPDATE recipients SET status='suppressed' WHERE id=?", (r["id"],))
            continue
        if store.x("UPDATE recipients SET status='sending', attempts=attempts+1 WHERE id=? AND status='ready'", (r["id"],)) != 1:
            continue
        m = build_message(r, campaign)
        item = {"id": r["id"], "to": [r["email"]], "subject": r["subject"], "body": m.get_body(("plain",)).get_content()}
        if a.html and r["body_html"]:
            item["htmlBody"] = m.get_body(("html",)).get_content()
        items.append(item)
    path = os.path.join(wd, "work", "mcp_%s.jsonl" % (a.batch or "all"))
    with open(path, "w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")
    verb = "create_draft" if a.draft else "send_message"
    final = "drafted" if a.draft else "sent"
    emit("claimed %d -> %s\nfor each line call the connector's %s with to/subject/body; then:\n"
         "  mb mark --ids <id,id,...> --status %s|failed [--error TEXT]" % (len(items), path, verb, final), store)


def cmd_mark(a):
    wd, store, campaign = ctx_open(a)
    if a.replied_file:
        _, (_, rows) = ingest.read_input(a.replied_file)
        n = 0
        for r in rows:
            n += store.x("UPDATE recipients SET flags=flags||',replied' WHERE email=? AND flags NOT LIKE '%replied%'", (r["email"].lower(),))
        emit("marked replied: %d (excluded from follow-ups)" % n, store)
        return
    ids = [i for i in (a.ids or "").split(",") if i]
    n = 0
    for rid in ids:
        r = store.one("SELECT step FROM recipients WHERE id=?", (rid,))
        if not r:
            continue
        if a.status == "sent":
            store.x("UPDATE recipients SET status='sent', message_id=?, sent_at=datetime('now'), last_error=NULL WHERE id=?", (a.message_id or "mcp", rid))
            store.event(rid, r["step"], "sent", a.message_id or "mcp")
        else:
            store.x("UPDATE recipients SET status=?, last_error=? WHERE id=?", (a.status, (a.error or "")[:300], rid))
            store.event(rid, r["step"], a.status, a.error or "")
        n += 1
    emit("marked %d as %s" % (n, a.status), store)


def cmd_status(a):
    wd, store, campaign = ctx_open(a)
    c = store.counts()
    emit("total=%d " % store.total() + " ".join("%s=%d" % kv for kv in sorted(c.items())) + " | sent_today=%d" % store.sent_today(), store)
    emit(crush.batch_digest(store), store)
    errs = store.q("SELECT last_error, COUNT(*) c FROM recipients WHERE last_error IS NOT NULL AND status IN ('failed','bounced','skipped') GROUP BY last_error ORDER BY c DESC LIMIT 3")
    for e in errs:
        emit("  err x%d: %s" % (e["c"], e["last_error"][:100]), store)


def cmd_retry(a):
    wd, store, _ = ctx_open(a)
    n = store.x("UPDATE recipients SET status='ready', last_error=NULL WHERE status='failed'")
    emit("re-queued %d failed (bounced are never retried; 'unknown' needs: mb send --resend-unknown)" % n, store)


def cmd_suppress(a):
    wd, store, _ = ctx_open(a)
    if a.action == "add":
        for e in a.emails:
            store.suppress(e, a.reason)
        emit("suppressed %d" % len(a.emails), store)
    elif a.action == "import":
        _, (_, rows) = ingest.read_input(a.file)
        for r in rows:
            if r["email"]:
                store.suppress(r["email"], a.reason)
        emit("suppressed %d from %s" % (len(rows), a.file), store)
    else:
        rows = store.q("SELECT email, reason FROM suppression ORDER BY ts DESC LIMIT 50")
        emit("\n".join("%s\t%s" % (r["email"], r["reason"]) for r in rows) or "(empty)", store)


def cmd_followup(a):
    wd, store, campaign = ctx_open(a)
    n = store.x(
        "UPDATE recipients SET status='pending', step=step+1, subject=NULL, body_text=NULL, body_html=NULL, snippet=NULL, "
        "variant=NULL, batch=NULL, source='template', message_id=NULL, last_error=NULL "
        "WHERE status='sent' AND flags NOT LIKE '%replied%' AND sent_at <= datetime('now', ?) "
        "AND email NOT IN (SELECT email FROM suppression)", ("-%d days" % a.days,))
    campaign["template"] = a.template
    save_json(os.path.join(wd, "campaign.json"), campaign)
    emit("follow-up step queued for %d recipients (sent >=%dd ago, no reply, not suppressed). now: mb render && mb plan" % (n, a.days), store)


def cmd_export(a):
    wd, store, _ = ctx_open(a)
    rows = store.q("SELECT id,email,name,status,variant,step,attempts,last_error,message_id,sent_at,flags FROM recipients" + (" WHERE status=?" if a.status else ""), (a.status,) if a.status else ())
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "email", "name", "status", "variant", "step", "attempts", "error", "message_id", "sent_at", "flags"])
        for r in rows:
            w.writerow([r[k] for k in r.keys()])
    emit("wrote %d rows to %s" % (len(rows), a.out), store)


def cmd_report(a):
    wd, store, _ = ctx_open(a)
    rows = store.q("SELECT variant, status, COUNT(*) c FROM recipients WHERE variant IS NOT NULL AND variant!='' GROUP BY variant, status ORDER BY variant")
    emit("A/B variants (sent counts; add replies via `mb mark --replied-file`):", store)
    per = {}
    for r in rows:
        per.setdefault(r["variant"], {})[r["status"]] = r["c"]
    for v, st in per.items():
        rep = store.one("SELECT COUNT(*) c FROM recipients WHERE variant=? AND flags LIKE '%replied%'", (v,))["c"]
        sent = st.get("sent", 0)
        emit("  %s: sent=%d replied=%d (%s%%)" % (v, sent, rep, round(100 * rep / sent) if sent else 0), store)
    emit(est.savings(store), store)


def cmd_savings(a):
    wd, store, _ = ctx_open(a)
    emit(est.savings(store), store)


def cmd_preflight(a):
    wd, store, campaign = ctx_open(a)
    problems = sender.preflight(campaign, a.transport, True)
    ready = store.one("SELECT COUNT(*) c FROM recipients WHERE status='ready'")["c"]
    emit(("preflight ok: %d ready via %s" % (ready, a.transport)) if not problems else "preflight problems:\n" + "\n".join("  - " + p for p in problems), store)
    sys.exit(1 if problems else 0)


def cmd_doctor(a):
    env = os.environ
    cfg = {
        "smtp": bool(env.get("MB_SMTP_HOST")), "resend": bool(env.get("RESEND_API_KEY")),
        "sendgrid": bool(env.get("SENDGRID_API_KEY")), "postmark": bool(env.get("POSTMARK_SERVER_TOKEN")),
    }
    ready = [k for k, v in cfg.items() if v]
    emit("mb %s | python %s | configured transports: %s | always available: eml, dryrun" % (
        __version__, sys.version.split()[0], ", ".join(ready) or "none (set env vars or use Gmail connector)"))


# --------------------------------------------------------------------- main
def build_parser():
    p = argparse.ArgumentParser(prog="mb", description="mailbatch: token-lean batch email engine")
    p.add_argument("--dir", help="workspace dir (default ./.mailbatch or $MB_DIR)")
    p.add_argument("--version", action="version", version=__version__)
    sp = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, **kw):
        s = sp.add_parser(name, **kw)
        s.set_defaults(fn=fn)
        return s

    add("init", cmd_init, help="create workspace")
    s = add("ingest", cmd_ingest, help="load recipients from md/txt/csv/tsv/json/xlsx/stdin(-)")
    s.add_argument("files", nargs="+")
    s.add_argument("--canon-gmail", action="store_true", help="treat a.b+x@gmail.com == ab@gmail.com when deduping")
    s.add_argument("--skip-role", action="store_true", help="skip info@/admin@/support@ style addresses")
    s.add_argument("--keep-disposable", action="store_true")
    s.add_argument("--fix-typos", action="store_true", help="auto-correct gmial.com -> gmail.com etc.")
    s = add("peek", cmd_peek, help="compressed overview of the list")
    s.add_argument("--head", type=int, default=2)
    s.add_argument("--tail", type=int, default=2)
    s = add("retrieve", cmd_retrieve, help="fetch omitted detail: invalid|duplicates|failed|domain:x|batch:N|id:X|email")
    s.add_argument("handle")
    s.add_argument("--limit", type=int, default=50)
    s.add_argument("--offset", type=int, default=0)
    s = add("estimate", cmd_estimate, help="token estimates per mode")
    s.add_argument("--n", type=int)
    s.add_argument("--agents", type=int, default=4)
    s.add_argument("--gmail", action="store_true", help="sending through Gmail connector (adds per-email tool calls)")
    add("check", cmd_check, help="check template variables against data")
    s = add("plan", cmd_plan, help="split into batches")
    s.add_argument("--batch-size", type=int)
    s.add_argument("--no-spread", action="store_true")
    s = add("render", cmd_render, help="fill templates (zero LLM tokens)")
    s.add_argument("--batch")
    s.add_argument("--allow-missing", action="store_true")
    s = add("preview", cmd_preview, help="show one rendered email")
    s.add_argument("--id")
    s.add_argument("--nth", type=int, default=0)
    s.add_argument("--html-out")
    s = add("personalize", cmd_personalize, help="export/import LLM work for one batch")
    s.add_argument("action", choices=["export", "import"])
    s.add_argument("file", nargs="?")
    s.add_argument("--batch", type=int)
    s.add_argument("--mode", choices=["snippet", "bespoke"], default="snippet")
    s.add_argument("--max-snippet", type=int, default=280)
    s.add_argument("--allow-urls", action="store_true")
    s = add("send", cmd_send, help="send ready emails (requires --yes)")
    s.add_argument("--transport", choices=sorted(transports.REGISTRY))
    s.add_argument("--batch", help="e.g. 3 | 1-4 | 2,5 | all")
    s.add_argument("--workers", type=int)
    s.add_argument("--rate", type=float, help="emails per minute across all workers (0 = unlimited)")
    s.add_argument("--daily-cap", type=int)
    s.add_argument("--limit", type=int, default=0)
    s.add_argument("--yes", action="store_true", help="user has approved the real send")
    s.add_argument("--resend-unknown", action="store_true")
    s = add("test-send", cmd_test_send, help="send first rendered email to YOUR address")
    s.add_argument("--to", required=True)
    s.add_argument("--transport", choices=sorted(transports.REGISTRY))
    s = add("mcp-queue", cmd_mcp_queue, help="claim batch for sending via a connector (Gmail MCP)")
    s.add_argument("--batch")
    s.add_argument("--limit", type=int, default=0)
    s.add_argument("--html", action="store_true")
    s.add_argument("--yes", action="store_true", help="user approved the real send")
    s.add_argument("--draft", action="store_true", help="drafts only; nothing is sent, no approval needed")
    s = add("mark", cmd_mark, help="record connector send results / replies")
    s.add_argument("--ids")
    s.add_argument("--status", choices=["sent", "drafted", "failed", "bounced"], default="sent")
    s.add_argument("--message-id")
    s.add_argument("--error")
    s.add_argument("--replied-file")
    add("status", cmd_status, help="live digest")
    add("retry-failed", cmd_retry)
    s = add("suppress", cmd_suppress, help="manage do-not-email list")
    s.add_argument("action", choices=["add", "import", "list"])
    s.add_argument("emails", nargs="*")
    s.add_argument("--file")
    s.add_argument("--reason", default="manual")
    s = add("followup", cmd_followup, help="queue a follow-up step for non-repliers")
    s.add_argument("--template", required=True)
    s.add_argument("--days", type=int, default=3)
    s = add("export", cmd_export, help="CSV of results")
    s.add_argument("--status")
    s.add_argument("--out", default="mailbatch-results.csv")
    add("report", cmd_report, help="A/B variants + savings")
    add("savings", cmd_savings, help="tokens avoided vs naive approach")
    s = add("preflight", cmd_preflight, help="compliance + sender checks for ANY channel (smtp/api/gmail-connector)")
    s.add_argument("--transport", default="smtp")
    add("doctor", cmd_doctor, help="show configured transports")
    return p


def main(argv=None):
    a = build_parser().parse_args(argv)
    if a.cmd == "personalize" and a.action == "export" and a.batch is None:
        sys.exit("personalize export needs --batch N")
    if a.cmd == "personalize" and a.action == "import" and not a.file:
        sys.exit("personalize import needs a FILE")
    if a.cmd == "suppress" and a.action == "import" and not a.file:
        sys.exit("suppress import needs --file")
    a.fn(a)


if __name__ == "__main__":
    main()
