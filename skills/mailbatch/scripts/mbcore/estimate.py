"""Token budgeting. Shown in the options popup so the user picks with real numbers.

All figures are ESTIMATES (~4 chars/token). Assumptions are printed with them.
"""
import math

TOOL_CALL_OVERHEAD = 170      # tokens per direct MCP send call (args wrapper + result)
AGENT_FIXED = 6000            # context a parallel sub-agent spends just to start
SETUP_FIXED = 3000            # skill load + summaries + a handful of CLI calls
SNIPPET_OUT = 45              # tokens for a 1-2 sentence personalised line
BESPOKE_OUT = 190             # tokens for a short full email
ROW_IN = 40                   # compact TSV row (id, name, company, role, note)
QA_FACTOR = 0.25              # reviewer pass on bespoke mail


def estimate(n, template_tokens=250, batch_size=50, agents=4, gmail_connector=False):
    nb = max(1, math.ceil(n / batch_size))
    email_tokens = template_tokens
    send_cost = n * (email_tokens + TOOL_CALL_OVERHEAD) if gmail_connector else 0

    least = SETUP_FIXED + template_tokens * 2 + send_cost
    mid = SETUP_FIXED + template_tokens * 2 + n * (ROW_IN + SNIPPET_OUT) + nb * 400 + send_cost
    unl = int(
        SETUP_FIXED + template_tokens * 2
        + n * (ROW_IN + BESPOKE_OUT) * (1 + QA_FACTOR)
        + nb * 400 + send_cost
    )
    naive = n * (ROW_IN + email_tokens + TOOL_CALL_OVERHEAD) + n * ROW_IN  # list in context + per-email tool call
    return {
        "n": n,
        "batches": nb,
        "least": least,
        "mid": mid,
        "unlimited": unl,
        "naive_baseline": naive,
        "parallel_agent_overhead": agents * AGENT_FIXED,
        "gmail_connector": gmail_connector,
    }


def fmt(e):
    def k(x):
        return "%.1fk" % (x / 1000.0) if x >= 1000 else str(int(x))

    lines = [
        "n=%d recipients, %d batches%s" % (e["n"], e["batches"], " (sending via Gmail connector: +per-email tool calls)" if e["gmail_connector"] else " (sending via script: 0 tokens per email)"),
        "LEAST     ~%s tokens  template-fill, model never sees the list" % k(e["least"]),
        "MID       ~%s tokens  + a short personalised line per recipient" % k(e["mid"]),
        "UNLIMITED ~%s tokens  fully bespoke email per recipient + QA pass" % k(e["unlimited"]),
        "naive 'paste list, one tool call per email' would be ~%s tokens" % k(e["naive_baseline"]),
        "parallel agents add ~%s tokens of fixed startup cost (same work, faster wall-clock)" % k(e["parallel_agent_overhead"]),
        "assumptions: ~4 chars/token, template %d tok, batch %d" % (250, e["n"] // max(e["batches"], 1) if e["batches"] else 0),
    ]
    return "\n".join(lines)


def savings(store, template_tokens=250):
    """Compare what the CLI actually surfaced to the model vs the naive approach."""
    n = store.total()
    shown_tokens = int(int(store.get_meta("emitted_chars", 0)) / 4)
    base = estimate(n, template_tokens)["naive_baseline"]
    saved = max(base - shown_tokens, 0)
    pct = round(100.0 * saved / base) if base else 0
    return "tokens shown to model by mb: ~%d | naive baseline: ~%d | avoided: ~%d (%d%%)  [estimate; excludes agent prose/personalisation output]" % (
        shown_tokens, base, saved, pct)
