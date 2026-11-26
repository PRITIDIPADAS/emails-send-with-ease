"""Render recipients into subject/text/html and build RFC-5322 messages."""
import hashlib
import html as _html
import json
import mimetypes
import os
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr

from .template import parse_template, render, text_to_html


def load_template(path):
    with open(path, "r", encoding="utf-8") as f:
        meta, body = parse_template(f.read())
    return meta, body


def recipient_ctx(row, campaign):
    fields = json.loads(row["fields"] or "{}")
    ctx = dict(campaign.get("vars", {}))
    ctx.update(fields)
    ctx["email"] = row["email"]
    ctx["id"] = row["id"]
    ctx["name"] = row["name"] or ""
    if row["snippet"]:
        ctx["snippet"] = row["snippet"]
    comp = campaign.get("compliance", {})
    url = comp.get("unsubscribe_url", "")
    if url:
        ctx["unsubscribe_url"] = render(url, ctx)[0]
    return ctx


def render_row(row, campaign, meta, body):
    """Returns dict(subject, body_text, body_html, variant, missing:set)."""
    ctx = recipient_ctx(row, campaign)
    seed = row["email"]
    subjects = meta.get("subjects") if isinstance(meta.get("subjects"), list) and meta.get("subjects") else None
    variant = ""
    if subjects:
        idx = int(hashlib.sha1(seed.encode()).hexdigest()[:8], 16) % len(subjects)
        subj_tpl = subjects[idx]
        variant = chr(ord("A") + idx)
    else:
        subj_tpl = meta.get("subject") or campaign.get("subject") or ""
        if isinstance(subj_tpl, list):
            subj_tpl = ""
    subject, m1 = render(subj_tpl, ctx, seed + "s")
    text, m2 = render(body, ctx, seed + "b")
    fmt = (meta.get("format") or "both").lower() if isinstance(meta.get("format"), str) else "both"
    html = text_to_html(text) if fmt in ("both", "html") else ""
    if fmt == "html":
        text = ""
    return {
        "subject": " ".join(subject.split()),
        "body_text": text.strip() + "\n",
        "body_html": html,
        "variant": variant,
        "missing": m1 | m2,
    }


def _footer(row, campaign):
    comp = campaign.get("compliance", {})
    ctx = recipient_ctx(row, campaign)
    lines = []
    addr = comp.get("postal_address", "")
    if addr:
        lines.append(addr)
    url = ctx.get("unsubscribe_url", "")
    mailto = comp.get("unsubscribe_mailto", "")
    if url:
        lines.append("Unsubscribe: " + url)
    elif mailto:
        lines.append("To unsubscribe, reply STOP or email " + mailto)
    return lines


def build_message(row, campaign):
    sender = campaign.get("from") or os.environ.get("MB_FROM", "")
    if not sender:
        raise ValueError("no sender: set campaign.json 'from' or env MB_FROM")
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = row["email"]
    msg["Subject"] = row["subject"]
    if campaign.get("reply_to"):
        msg["Reply-To"] = campaign["reply_to"]
    domain = parseaddr(sender)[1].rsplit("@", 1)[-1] or "localhost"
    msg["Message-ID"] = make_msgid(domain=domain)
    msg["Date"] = formatdate(localtime=False)
    comp = campaign.get("compliance", {})
    ctx = recipient_ctx(row, campaign)
    unsub = []
    if comp.get("unsubscribe_mailto"):
        unsub.append("<mailto:%s?subject=unsubscribe>" % comp["unsubscribe_mailto"])
    if ctx.get("unsubscribe_url"):
        unsub.append("<%s>" % ctx["unsubscribe_url"])
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    if unsub:
        msg["List-Unsubscribe"] = ", ".join(unsub)
    foot = _footer(row, campaign)
    text = (row["body_text"] or "").rstrip() + ("\n\n-- \n" + "\n".join(foot) if foot else "") + "\n"
    msg.set_content(text)
    if row["body_html"]:
        ft = "".join('<br>%s' % _html.escape(x) for x in foot)
        htm = row["body_html"] + ('<p style="color:#888;font-size:12px">--%s</p>' % ft if foot else "")
        msg.add_alternative(htm, subtype="html")
    for path in campaign.get("attachments", []):
        ctype, _ = mimetypes.guess_type(path)
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        with open(path, "rb") as f:
            msg.add_attachment(f.read(), maintype=maintype, subtype=subtype, filename=os.path.basename(path))
    return msg
