"""Zero-token template engine.

Syntax
  {{var}}                  value, empty -> reported as missing
  {{var|fallback text}}    fallback when empty        e.g. {{first_name|there}}
  {{var|title}}            filters: title upper lower first
  {{#if var}}..{{else}}..{{/if}}   {{#unless var}}..{{/unless}}
  [[Hi|Hello|Hey]]         spintax, picked deterministically per recipient
Front matter (optional):
  ---
  subject: Quick question, {{first_name|there}}
  subjects:                # A/B variants (assigned deterministically)
    - Variant A
    - Variant B
  ---
"""
import hashlib
import html
import re

FILTERS = {
    "title": lambda s: s.title(),
    "upper": lambda s: s.upper(),
    "lower": lambda s: s.lower(),
    "first": lambda s: s.split()[0] if s.split() else s,
}

_BLOCK = re.compile(r"\{\{#(if|unless)\s+([\w.]+)\s*\}\}((?:(?!\{\{#(?:if|unless)).)*?)\{\{/\1\}\}", re.S)
_VAR = re.compile(r"\{\{\s*([\w.]+)\s*((?:\|[^{}|]*)*)\}\}")
_SPIN = re.compile(r"\[\[([^\[\]]+?)\]\]")


def parse_template(text):
    """Return (meta, body). Tiny YAML-ish front matter parser (no deps)."""
    meta, body = {}, text
    fm = re.match(r"^---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)(.*)$", text, re.S)
    if fm:
        head, body = fm.group(1), fm.group(2)
        key = None
        for ln in head.splitlines():
            m = re.match(r"^([A-Za-z_]\w*)\s*:\s*(.*)$", ln)
            if m:
                key = m.group(1)
                val = m.group(2).strip()
                meta[key] = val if val else []
            elif ln.strip().startswith("- ") and key:
                if not isinstance(meta.get(key), list):
                    meta[key] = []
                meta[key].append(ln.strip()[2:].strip())
    return meta, body.strip("\n") + "\n"


def template_vars(*texts):
    names = set()
    for t in texts:
        for m in _BLOCK.finditer(t):
            names.add(m.group(2))
        for m in _VAR.finditer(t):
            names.add(m.group(1))
        for m in re.finditer(r"\{\{#(?:if|unless)\s+([\w.]+)\s*\}\}", t):
            names.add(m.group(1))
    return sorted(names)


def _pick(seed, idx, n):
    h = hashlib.sha1(("%s|%s" % (seed, idx)).encode()).hexdigest()
    return int(h[:8], 16) % n


def render(text, ctx, seed=""):
    """Render template string. Returns (output, missing_vars:set)."""
    missing = set()

    # 1. spintax
    counter = [0]

    def spin(m):
        opts = [o for o in m.group(1).split("|")]
        counter[0] += 1
        return opts[_pick(seed, counter[0], len(opts))]

    text = _SPIN.sub(spin, text)

    # 2. conditionals (innermost first, repeated)
    def block(m):
        kind, var, inner = m.group(1), m.group(2), m.group(3)
        yes, _, no = inner.partition("{{else}}")
        truthy = bool(str(ctx.get(var, "") or "").strip())
        if kind == "unless":
            truthy = not truthy
        return yes if truthy else no

    for _ in range(10):
        new = _BLOCK.sub(block, text)
        if new == text:
            break
        text = new

    # 3. variables
    def var(m):
        name, rest = m.group(1), m.group(2)
        val = str(ctx.get(name, "") or "").strip()
        segs = [s.strip() for s in rest.split("|")[1:]] if rest else []
        fallback = None
        filters = []
        for s in segs:
            if s in FILTERS:
                filters.append(s)
            elif fallback is None:
                fallback = s
        if not val:
            if fallback is not None:
                return fallback
            missing.add(name)
            return ""
        for f in filters:
            val = FILTERS[f](val)
        return val

    return _VAR.sub(var, text), missing


def text_to_html(text):
    """Minimal, safe plain-text -> HTML (paragraphs, line breaks, autolinks, **bold**)."""
    paras = re.split(r"\n{2,}", text.strip())
    out = []
    for p in paras:
        e = html.escape(p)
        e = re.sub(r"(https?://[^\s<]+)", r'<a href="\1">\1</a>', e)
        e = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", e)
        out.append("<p>%s</p>" % e.replace("\n", "<br>\n"))
    return (
        '<div style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;font-size:15px;line-height:1.5">'
        + "\n".join(out)
        + "</div>"
    )
