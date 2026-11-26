# Modes

Three independent choices, one popup. Combine freely.

## Token budget × content

| | Auto-fill template | Personalized per recipient |
|---|---|---|
| **Least** | Model writes the template once. `render` + `send` are scripts. Model sees ~300 tokens per CLI call. | Model writes a ≤25-word line only for rows with context data (`notes`, `company`, `role`). |
| **Mid** | Same, plus A/B subjects via `subjects:` front matter. | One 1-2 sentence line per recipient, written per batch from a compact TSV, merged into the template with `{{snippet}}`. |
| **Unlimited** | Same, plus reviewer sample pass. | Bespoke subject + body per recipient, QA reviewer agent, optional A/B subjects. |

Rough cost shape (see `mb estimate` for your numbers):

- Least: fixed ≈ 3k tokens regardless of list size (10 or 10,000 recipients).
- Mid: ≈ 85 tokens per recipient.
- Unlimited: ≈ 290 tokens per recipient.
- Gmail connector sending adds ≈ (email tokens + 170) per recipient; SMTP/API sending adds 0.

## Execution

| | When | Cost |
|---|---|---|
| Sequential batches | Strict provider limits, first send of a new domain | Slowest, zero overhead |
| Parallel batches | Default for scripted sends | `--workers N` threads, shared rate limiter, zero tokens |
| Parallel agents | Mid/Unlimited personalization on large lists, or Gmail-connector sends | ~6k tokens startup per agent; wall-clock divided by agent count |

Agents are for *model work* (writing snippets/bespoke mail, connector calls). Scripts already parallelize
sending; do not use agents to parallelize something a thread pool does for free.

## Send behavior

| Choice | What happens |
|---|---|
| Test then confirm | `test-send` to the user's own address, user confirms in chat, then `send --yes` |
| Auto-send after preview | User pre-approved the whole run in the popup (count, sender, sample subject were shown). Preflight must still pass. |
| Drafts / .eml only | Nothing leaves the machine (`eml`, `dryrun`) or Gmail `create_draft` via `mcp-queue --draft` |

## Follow-ups

`mb followup --template followup.md --days 3` re-queues recipients who were sent ≥3 days ago, have not replied
(`mb mark --replied-file replies.txt`) and are not suppressed, then `render`/`plan`/`send` as usual.
