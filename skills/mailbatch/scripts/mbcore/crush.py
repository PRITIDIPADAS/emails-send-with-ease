"""Context-lean views of the recipient list (Headroom-inspired).

SmartCrusher idea : show the model the *shape* + the rows that matter
                    (errors, outliers, first/last), never the whole list.
CCR idea          : everything omitted is cached and retrievable on demand by
                    a handle (`mb retrieve <handle>`), so compression is lossless
                    from the model's point of view.
Live-zone idea    : status views show only what changed; finished batches are
                    collapsed to a one-line digest.
"""
import json
from collections import Counter

HANDLES = {
    "invalid": "status='invalid'",
    "failed": "status IN ('failed','bounced')",
    "sent": "status='sent'",
    "pending": "status='pending'",
    "ready": "status='ready'",
    "skipped": "status IN ('skipped','suppressed')",
    "unknown": "status='unknown'",
    "role": "flags LIKE '%role%'",
    "disposable": "flags LIKE '%disposable%'",
    "typos": "flags LIKE '%typo:%'",
    "all": "1=1",
}


def _row_line(r):
    extra = ""
    if r["last_error"]:
        extra = "\t" + r["last_error"][:80]
    return "%s\t%s\t%s\t%s%s" % (r["id"], r["email"], r["name"] or "-", r["status"], extra)


def summary(store, head=2, tail=2, max_chars=1400):
    n = store.total()
    if n == 0:
        return "empty: no recipients yet (run: mb ingest <file>)"
    counts = store.counts()
    rows = store.q("SELECT email, fields, name FROM recipients WHERE status!='invalid'")
    dom = Counter(r["email"].rsplit("@", 1)[-1] for r in rows)
    fill = Counter()
    for r in rows:
        fl = json.loads(r["fields"] or "{}")
        for k, v in fl.items():
            if v:
                fill[k] += 1
        if r["name"]:
            fill["name"] += 1
    m = max(len(rows), 1)
    cols = ", ".join("%s(%d%%)" % (k, round(100 * v / m)) for k, v in fill.most_common(12))
    st = " ".join("%s=%d" % (k, v) for k, v in sorted(counts.items()))
    top = ", ".join("%s x%d" % d for d in dom.most_common(6))
    anomalies = []
    for h in ("invalid", "role", "disposable", "typos"):
        c = store.one("SELECT COUNT(*) c FROM recipients WHERE " + HANDLES[h])["c"]
        if c:
            anomalies.append("%s=%d [mb retrieve %s]" % (h, c, h))
    dups = store.cache_get("duplicates") or []
    if dups:
        anomalies.append("duplicates=%d [mb retrieve duplicates]" % len(dups))
    hd = store.q("SELECT * FROM recipients WHERE status!='invalid' ORDER BY rowid LIMIT ?", (head,))
    tl = store.q("SELECT * FROM recipients WHERE status!='invalid' ORDER BY rowid DESC LIMIT ?", (tail,))[::-1]
    out = [
        "recipients=%d  %s" % (n, st),
        "columns: %s" % (cols or "email only"),
        "top domains: %s  (unique domains=%d)" % (top, len(dom)),
        "anomalies: %s" % ("; ".join(anomalies) if anomalies else "none"),
        "head:",
    ]
    out += ["  " + _row_line(r) for r in hd]
    if n > head + tail:
        out.append("  ... %d more [mb retrieve all --limit 50]" % (n - head - tail))
    out.append("tail:")
    out += ["  " + _row_line(r) for r in tl]
    text = "\n".join(out)
    return text if len(text) <= max_chars else text[: max_chars - 20] + "\n...[truncated]"


def retrieve(store, handle, limit=50, offset=0):
    """CCR retrieval. handle = named bucket | domain:x | id:abcd1234 | email | batch:N"""
    if handle in ("duplicates", "invalid_raw", "typos_raw", "import_rejects"):
        data = store.cache_get(handle) or []
        page = data[offset : offset + limit]
        lines = [json.dumps(x, ensure_ascii=False) for x in page]
        more = len(data) - offset - len(page)
        if more > 0:
            lines.append("... %d more (--offset %d)" % (more, offset + limit))
        return "\n".join(lines) or "(none)"
    if handle in HANDLES:
        where, args = HANDLES[handle], ()
    elif handle.startswith("domain:"):
        where, args = "email LIKE ?", ("%@" + handle[7:],)
    elif handle.startswith("batch:"):
        where, args = "batch=?", (int(handle[6:]),)
    elif handle.startswith("id:"):
        where, args = "id=?", (handle[3:],)
    elif "@" in handle:
        where, args = "email=?", (handle.lower(),)
    else:
        return "unknown handle '%s'. valid: %s, domain:X, batch:N, id:X, or an email" % (handle, ", ".join(sorted(HANDLES)))
    total = store.one("SELECT COUNT(*) c FROM recipients WHERE " + where, args)["c"]
    rows = store.q("SELECT * FROM recipients WHERE %s ORDER BY rowid LIMIT ? OFFSET ?" % where, args + (limit, offset))
    lines = [_row_line(r) for r in rows]
    if total > offset + len(rows):
        lines.append("... %d more (--offset %d)" % (total - offset - len(rows), offset + limit))
    return "\n".join(lines) or "(none)"


def batch_digest(store):
    """One line per finished batch, full detail only for batches with problems (live-zone)."""
    rows = store.q(
        "SELECT batch, status, COUNT(*) c FROM recipients WHERE batch IS NOT NULL GROUP BY batch, status ORDER BY batch"
    )
    per = {}
    for r in rows:
        per.setdefault(r["batch"], {})[r["status"]] = r["c"]
    done, lines = 0, []
    for b, st in sorted(per.items()):
        bad = sum(v for k, v in st.items() if k in ("failed", "bounced", "unknown", "sending"))
        open_ = sum(v for k, v in st.items() if k in ("ready", "pending"))
        if bad or open_:
            lines.append("batch %d: %s" % (b, " ".join("%s=%d" % kv for kv in sorted(st.items()))))
        else:
            done += 1
    head = "batches done=%d" % done if done else ""
    return "\n".join(([head] if head else []) + lines) or "no batches planned"
