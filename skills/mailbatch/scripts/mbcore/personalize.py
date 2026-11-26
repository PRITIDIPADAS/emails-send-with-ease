"""Bridge between the script world (cheap) and the LLM world (costly, optional).

export : writes a compact TSV for one batch (only columns the model needs, values
         truncated) -> the model reads a file instead of receiving rows inline, and
         writes back JSONL. Parallel agents each take different batch numbers.
import : validates the model's JSONL (no placeholders, length caps, known ids) and
         stores it. Rejects are cached, never silently sent.
"""
import json
import os
import re

from .template import text_to_html

PLACEHOLDER = re.compile(r"(\{\{|\}\}|\[\[|\]\]|\[[A-Z][A-Za-z ]{2,20}\]|<[A-Z][A-Za-z ]{2,20}>|lorem ipsum)", re.I)
URL = re.compile(r"https?://", re.I)


def _trim(v, n):
    v = " ".join(str(v).split())
    return v if len(v) <= n else v[: n - 1] + "…"


def export_batch(store, workdir, batch, mode="snippet", max_cell=140):
    rows = store.q(
        "SELECT * FROM recipients WHERE batch=? AND status IN ('pending','ready') AND source='template' ORDER BY rowid",
        (batch,),
    )
    if not rows:
        return None, 0
    keys = []
    parsed = []
    for r in rows:
        f = json.loads(r["fields"] or "{}")
        parsed.append(f)
        for k in f:
            if k not in keys and k not in ("last_name",):
                keys.append(k)
    keys = keys[:8]
    os.makedirs(os.path.join(workdir, "work"), exist_ok=True)
    path = os.path.join(workdir, "work", "b%03d.in.tsv" % batch)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\t".join(["id", "name"] + keys) + "\n")
        for r, fl in zip(rows, parsed):
            cells = [r["id"], _trim(r["name"] or "", 60)] + [_trim(fl.get(k, ""), max_cell) for k in keys]
            f.write("\t".join(cells) + "\n")
    return path, len(rows)


def import_results(store, path, mode="snippet", max_snippet=280, allow_urls=False):
    ok, rejects = 0, []
    with open(path, "r", encoding="utf-8") as f:
        lines = [ln for ln in f.read().splitlines() if ln.strip()]
    for i, ln in enumerate(lines, 1):
        try:
            o = json.loads(ln)
            rid = o["id"]
        except Exception:
            rejects.append((i, "", "bad json"))
            continue
        r = store.one("SELECT status, source FROM recipients WHERE id=?", (rid,))
        if not r:
            rejects.append((i, rid, "unknown id"))
            continue
        if r["status"] not in ("pending", "ready"):
            rejects.append((i, rid, "status=" + r["status"]))
            continue
        if mode == "snippet":
            s = " ".join(str(o.get("snippet", "")).split())
            if not s:
                rejects.append((i, rid, "empty snippet"))
            elif len(s) > max_snippet:
                rejects.append((i, rid, "snippet too long (%d>%d)" % (len(s), max_snippet)))
            elif PLACEHOLDER.search(s):
                rejects.append((i, rid, "placeholder text"))
            elif URL.search(s) and not allow_urls:
                rejects.append((i, rid, "url in snippet"))
            else:
                store.x("UPDATE recipients SET snippet=? WHERE id=?", (s, rid))
                ok += 1
        else:  # bespoke
            subj = " ".join(str(o.get("subject", "")).split())
            body = str(o.get("body", "")).strip()
            if not subj or not body:
                rejects.append((i, rid, "missing subject/body"))
            elif len(subj) > 150 or len(body) > 5000:
                rejects.append((i, rid, "too long"))
            elif PLACEHOLDER.search(subj + body):
                rejects.append((i, rid, "placeholder text"))
            else:
                store.x(
                    "UPDATE recipients SET subject=?, body_text=?, body_html=?, source='llm', status='ready' WHERE id=?",
                    (subj, body + "\n", text_to_html(body), rid),
                )
                ok += 1
    store.cache_put("import_rejects", "list", [{"line": a, "id": b, "why": c} for a, b, c in rejects])
    return ok, rejects
