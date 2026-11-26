"""Recipient ingestion with format detection, parsing, and validation.

Detect the input shape, select the matching parser, normalize fields, validate
addresses, and identify duplicates. Accepts JSON, JSONL, CSV/TSV, Markdown
tables, `key: value` blocks, bullet lists, `Name <email>` lines, mailto links,
or prose containing email addresses.
"""
import csv
import io
import json
import re

from .util import short_id

STRICT = re.compile(r"^[A-Za-z0-9._%+'\-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,}$")
LOOSE = re.compile(r"[^\s,;:<>()\[\]\"'|]+@[^\s,;<>()\[\]\"'|]+")

ALIASES = {
    "email": "email", "e-mail": "email", "mail": "email", "email_address": "email",
    "emailaddress": "email", "email address": "email", "e_mail": "email",
    "name": "name", "full_name": "name", "fullname": "name", "full name": "name", "contact": "name",
    "first_name": "first_name", "firstname": "first_name", "first": "first_name", "first name": "first_name",
    "given_name": "first_name",
    "last_name": "last_name", "lastname": "last_name", "last": "last_name", "last name": "last_name",
    "surname": "last_name", "family_name": "last_name",
    "company": "company", "organization": "company", "organisation": "company", "org": "company",
    "employer": "company", "account": "company",
    "title": "role", "job_title": "role", "role": "role", "position": "role",
}

TYPO_DOMAINS = {
    "gmial.com": "gmail.com", "gamil.com": "gmail.com", "gmai.com": "gmail.com", "gmail.co": "gmail.com",
    "gmail.con": "gmail.com", "gnail.com": "gmail.com", "hotmial.com": "hotmail.com", "hotmai.com": "hotmail.com",
    "hotmail.con": "hotmail.com", "yahooo.com": "yahoo.com", "yaho.com": "yahoo.com", "yahoo.con": "yahoo.com",
    "outlok.com": "outlook.com", "outlook.con": "outlook.com", "iclod.com": "icloud.com", "icloud.con": "icloud.com",
}
ROLE_LOCALS = {
    "info", "admin", "administrator", "support", "sales", "contact", "hello", "help", "office", "billing",
    "noreply", "no-reply", "donotreply", "postmaster", "webmaster", "abuse", "hostmaster", "mailer-daemon",
}
DISPOSABLE = {
    "mailinator.com", "guerrillamail.com", "10minutemail.com", "tempmail.com", "trashmail.com",
    "yopmail.com", "throwawaymail.com", "sharklasers.com", "getnada.com", "dispostable.com",
}


def _clean_email(tok):
    t = tok.strip().strip("<>()[]\"'`*_")
    t = re.sub(r"^mailto:", "", t, flags=re.I)
    t = t.split("?")[0]
    t = t.rstrip(".,;:!)")
    return t


def _norm_key(k):
    k = (k or "").strip().lower()
    if k in ALIASES:
        return ALIASES[k]
    k2 = k.replace("-", "_").replace(" ", "_")
    if k2 in ALIASES:
        return ALIASES[k2]
    return re.sub(r"[^a-z0-9_]+", "_", k).strip("_")


def _first_last(name):
    parts = (name or "").replace(",", " ").split()
    if not parts:
        return "", ""
    return parts[0], (parts[-1] if len(parts) > 1 else "")


def _finish_row(raw, line):
    """raw: dict with at least email-ish key. Returns normalised dict."""
    row = {}
    extra = {}
    for k, v in raw.items():
        if v is None:
            continue
        v = str(v).strip()
        nk = _norm_key(k)
        if nk in ("email", "name", "first_name", "last_name", "company", "role"):
            row[nk] = v
        elif nk:
            extra[nk] = v
    email = _clean_email(row.get("email", ""))
    name = row.get("name", "")
    if not name and (row.get("first_name") or row.get("last_name")):
        name = (row.get("first_name", "") + " " + row.get("last_name", "")).strip()
    fn, ln = _first_last(name)
    fields = {k: v for k, v in row.items() if k not in ("email", "name") and v}
    fields.update(extra)
    if not fields.get("first_name") and fn:
        fields["first_name"] = fn
    if not fields.get("last_name") and ln:
        fields["last_name"] = ln
    return {"email": email, "name": name, "fields": fields, "src_line": line}


# ---------------------------------------------------------------- parsers
def _parse_json(text):
    text = text.strip()
    rows = []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = [json.loads(ln) for ln in text.splitlines() if ln.strip()]  # JSONL
    if isinstance(data, dict):
        for v in data.values():
            if isinstance(v, list):
                data = v
                break
        else:
            data = [data]
    for i, item in enumerate(data, 1):
        if isinstance(item, str):
            rows.append(_finish_row({"email": item}, i))
        elif isinstance(item, dict):
            rows.append(_finish_row(item, i))
    return rows


def _parse_md_table(lines):
    rows, header = [], None
    for i, ln in enumerate(lines, 1):
        s = ln.strip()
        if not s.startswith("|") and "|" not in s:
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c) and any(cells):
            continue
        if header is None:
            header = cells
            continue
        raw = {header[j]: cells[j] for j in range(min(len(header), len(cells)))}
        rows.append(_finish_row(raw, i))
    return rows


def _parse_delimited(text, delim):
    rdr = csv.reader(io.StringIO(text), delimiter=delim)
    allrows = [r for r in rdr if any(c.strip() for c in r)]
    if not allrows:
        return []
    has_header = not any("@" in c for c in allrows[0])
    if has_header:
        header, body = allrows[0], allrows[1:]
    else:
        header = ["email", "name", "company", "role"] + ["col%d" % i for i in range(5, 40)]
        body = allrows
    out = []
    for i, r in enumerate(body, 2 if has_header else 1):
        out.append(_finish_row({header[j]: r[j] for j in range(min(len(header), len(r)))}, i))
    return out


def _parse_blocks(lines):
    rows, cur, start = [], {}, 1
    for i, ln in enumerate(lines + [""], 1):
        if not ln.strip():
            if cur:
                rows.append(_finish_row(cur, start))
                cur = {}
            start = i + 1
            continue
        m = re.match(r"^\s*[-*]?\s*([A-Za-z][\w \-]{0,30}?)\s*:\s*(.+)$", ln)
        if m:
            cur[m.group(1)] = m.group(2)
    return rows


def _clean_name(s):
    s = re.sub(r"mailto:\s*$", "", s)
    s = re.sub(r"^\s*(?:[-*+•>]|\d+[.)])\s*", "", s)          # bullets / numbering
    s = re.sub(r"\[([^\]]*)\]\(\s*$", r"\1", s)               # markdown link text
    s = re.sub(r"[\s:\-–—,(<\[]+$", "", s)                    # trailing separators
    return s.strip("\"'*_ ")


def _parse_lines(lines):
    rows = []
    for i, ln in enumerate(lines, 1):
        if "@" not in ln:
            continue
        toks = LOOSE.findall(ln)
        if not toks:
            continue
        # 'email, name, company' style (comma/tab/pipe split, email first)
        parts = [p.strip() for p in re.split(r"[,\t|;]", ln) if p.strip()]
        if len(toks) == 1 and len(parts) > 1 and "@" in parts[0]:
            raw = {"email": parts[0], "name": parts[1], "company": parts[2] if len(parts) > 2 else ""}
            rows.append(_finish_row(raw, i))
            continue
        for tok in toks:
            e = _clean_email(tok)
            name = ""
            m = re.search(r"([^<>\n,;|]+?)\s*<\s*" + re.escape(tok.strip("<>")) + r"\s*>", ln)
            if m:
                name = _clean_name(m.group(1))
            elif len(toks) == 1:
                name = _clean_name(ln.split(tok)[0])
                if len(name.split()) > 4 or "@" in name:
                    name = ""
            rows.append(_finish_row({"email": e, "name": name}, i))
    return rows


def _parse_xlsx(path):
    try:
        import openpyxl  # optional
    except ImportError:
        raise SystemExit("xlsx needs `pip install openpyxl`, or export the sheet to CSV.")
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    it = ws.iter_rows(values_only=True)
    header = [str(c or "") for c in next(it)]
    out = []
    for i, r in enumerate(it, 2):
        out.append(_finish_row({header[j]: ("" if r[j] is None else r[j]) for j in range(min(len(header), len(r)))}, i))
    return out


def detect_and_parse(text, filename=""):
    """Detect the input format and return (format_name, normalized_rows)."""
    s = text.lstrip("\ufeff").strip()
    lines = s.splitlines()
    if s[:1] in "[{":
        try:
            return "json", _parse_json(s)
        except Exception:
            pass
    pipe_lines = [ln for ln in lines if ln.count("|") >= 2]
    if len(pipe_lines) >= 2 and any(re.search(r"\|\s*:?-{2,}", ln) for ln in pipe_lines):
        return "markdown-table", _parse_md_table(lines)
    if len(lines) >= 2:
        for delim, name in (("\t", "tsv"), (",", "csv"), (";", "csv-semicolon")):
            counts = [ln.count(delim) for ln in lines[:20] if ln.strip()]
            if counts and min(counts) >= 1 and max(counts) - min(counts) <= 1 and (
                "@" in lines[0] or re.search(r"e-?mail", lines[0], re.I)
            ):
                return name, _parse_delimited(s, delim)
    if any(re.match(r"^\s*[-*]?\s*e-?mail\s*:", ln, re.I) for ln in lines):
        return "key-value-blocks", _parse_blocks(lines)
    return "lines", _parse_lines(lines)


def read_input(path_or_dash):
    import sys

    if path_or_dash == "-":
        return "stdin", detect_and_parse(sys.stdin.read())
    if path_or_dash.lower().endswith((".xlsx", ".xlsm")):
        return "xlsx", ("xlsx", _parse_xlsx(path_or_dash))
    with open(path_or_dash, "r", encoding="utf-8-sig", errors="replace") as f:
        text = f.read()
    return path_or_dash, detect_and_parse(text, path_or_dash)


# ------------------------------------------------------------- validation
def classify(row, canon_gmail=False):
    """Return (status, flags[]) for a normalised row."""
    email = row["email"]
    flags = []
    if not STRICT.match(email):
        return "invalid", ["syntax"]
    local, domain = email.lower().rsplit("@", 1)
    if len(email) > 254 or len(local) > 64 or ".." in email:
        return "invalid", ["length-or-dots"]
    if domain in TYPO_DOMAINS:
        flags.append("typo:" + TYPO_DOMAINS[domain])
    if local in ROLE_LOCALS:
        flags.append("role")
    if domain in DISPOSABLE:
        flags.append("disposable")
    return "pending", flags


def canon_key(email, canon_gmail):
    e = email.lower()
    if canon_gmail and e.endswith(("@gmail.com", "@googlemail.com")):
        local, _ = e.split("@")
        local = local.split("+")[0].replace(".", "")
        return local + "@gmail.com"
    return e


def load_into_store(store, rows, *, canon_gmail=False, skip_role=False, skip_disposable=True, fix_typos=False):
    """Insert rows. Returns summary dict. Duplicates/invalids are cached for retrieval."""
    seen = {canon_key(r["email"], canon_gmail): r["email"] for r in store.q("SELECT email FROM recipients")}
    added, dups, invalid, typos, skipped = 0, [], [], [], []
    batch = []
    for row in rows:
        raw_email = row["email"]
        if not raw_email:
            invalid.append({"line": row["src_line"], "value": ""})
            continue
        status, flags = classify(row, canon_gmail)
        if status == "invalid":
            invalid.append({"line": row["src_line"], "value": raw_email})
            rid = short_id(raw_email or "empty-%s" % row["src_line"])
            batch.append((rid, raw_email.lower(), row["name"], json.dumps(row["fields"]), "invalid", ",".join(flags), row["src_line"]))
            seen.setdefault(raw_email.lower(), raw_email)
            continue
        for fl in flags:
            if fl.startswith("typo:") and fix_typos:
                row["email"] = raw_email.rsplit("@", 1)[0] + "@" + fl.split(":", 1)[1]
                flags = [f for f in flags if f != fl]
                typos.append({"line": row["src_line"], "from": raw_email, "to": row["email"]})
        for fl in flags:
            if fl.startswith("typo:"):
                typos.append({"line": row["src_line"], "email": raw_email, "suggest": fl.split(":", 1)[1]})
        key = canon_key(row["email"], canon_gmail)
        if key in seen:
            dups.append({"line": row["src_line"], "email": row["email"], "first": seen[key]})
            continue
        seen[key] = row["email"]
        if "disposable" in flags and skip_disposable:
            status = "skipped"
        if "role" in flags and skip_role:
            status = "skipped"
        if store.is_suppressed(row["email"]):
            status = "suppressed"
        email = row["email"].lower()
        batch.append((short_id(email), email, row["name"], json.dumps(row["fields"]), status, ",".join(flags), row["src_line"]))
        if status == "pending":
            added += 1
        else:
            skipped.append(email)
    store.many(
        "INSERT OR IGNORE INTO recipients(id,email,name,fields,status,flags,src_line) VALUES(?,?,?,?,?,?,?)", batch
    )
    store.cache_put("duplicates", "list", dups)
    store.cache_put("invalid_raw", "list", invalid)
    store.cache_put("typos_raw", "list", typos)
    return {"added": added, "duplicates": len(dups), "invalid": len(invalid), "typos": len(typos), "skipped": len(skipped)}
