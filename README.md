# emails-send-with-ease (the `mailbatch` skill)

[![CI](https://github.com/PRITIDIPADAS/emails-send-with-ease/actions/workflows/ci.yml/badge.svg)](https://github.com/PRITIDIPADAS/emails-send-with-ease/actions)
![python](https://img.shields.io/badge/python-3.9%2B-blue) ![deps](https://img.shields.io/badge/dependencies-none-brightgreen) ![license](https://img.shields.io/badge/license-MIT-green)

**A Claude skill for sending email to lists in batches, with a token budget you choose.**

Give Claude a list of recipients (Markdown, text, CSV, JSON, Excel, or just pasted into chat) and it asks four questions, then runs the job:

| Question | Options |
|---|---|
| **Token budget** | Least · Mid · Unlimited |
| **Content** | Auto-fill template · Personalized per recipient |
| **Execution** | Parallel batches · Sequential batches · Parallel agents |
| **Send behavior** | Test then confirm · Auto-send after preview · Drafts only |

The core idea: **scripts do the volume, the model does only the judgment.** The recipient list lives in SQLite, not in the model's context. Rendering, batching, rate-limiting, retries, de-duplication and sending are plain Python (stdlib only, zero dependencies).

## Token cost

Numbers from `mb estimate` for a 1,000-recipient list (approximate, ~4 chars/token):

| Mode | Model tokens | What the model does |
|---|---|---|
| **Least** | ~3.5k, flat | Writes the template once. Never reads the list. |
| **Mid** | ~97k | + one short personalized line per recipient |
| **Unlimited** | ~299k | Bespoke email per recipient + reviewer pass |
| Naive (paste list, one tool call per email) | ~500k | |

Sending through SMTP/API costs **0 tokens per email**. Sending through the Gmail connector costs roughly (email length + 170) tokens per email, so use it only when no SMTP/API is configured.

## Install

**As a Claude Code plugin**
```
/plugin marketplace add PRITIDIPADAS/emails-send-with-ease
/plugin install mailbatch@mailbatch
```

**As a plain skill** (Claude Code, or any app that loads skill folders)
```bash
git clone https://github.com/PRITIDIPADAS/emails-send-with-ease
cp -r emails-send-with-ease/skills/mailbatch ~/.claude/skills/
```
Python 3.9+ is the only requirement. `.xlsx` input optionally uses `openpyxl`.

## Use

Just ask:

> Send this list in batches: `leads.md`. Use my template in `pitch.md`.

Claude ingests the file, shows a compressed overview (counts, columns, top domains, anomalies), pops up the four questions with live token estimates, builds the emails, previews one, and sends only after the approval you chose.

You can also drive the engine directly:

```bash
mb=skills/mailbatch/scripts/mb.py
python3 $mb init                       # .mailbatch/ workspace (git-ignored)
python3 $mb ingest leads.md            # any format; prints a compressed overview
python3 $mb estimate                   # token numbers per mode
python3 $mb plan --batch-size 50       # domain-spread batches
python3 $mb render                     # fill templates, zero tokens
python3 $mb preview                    # look at one
python3 $mb send --transport smtp --workers 8 --rate 120 --yes
python3 $mb status                     # one-line digest
```

## Features

**Input**
- Auto-detects JSON/JSONL, CSV/TSV, Markdown tables, `key: value` blocks, bullet lists, `Name <email>`, `mailto:` links, prose, Excel
- Validation: syntax, typo domains (`gmial.com`), role addresses, disposable domains, duplicates (optional Gmail dot/plus canonicalization)
- Everything flagged is one handle away: `mb retrieve invalid | duplicates | typos | role | domain:x.com`

**Templates (zero tokens)**
- `{{var}}`, `{{var|fallback}}`, filters, `{{#if}}…{{else}}…{{/if}}`, `{{#unless}}`
- Spintax `[[Hi|Hello|Hey]]`, deterministic per recipient
- A/B subjects with per-variant reply reporting
- Rows with missing data are skipped, never sent as "Hi ,"

**Personalization**
- Compact TSV out, JSONL in, validated on import (placeholders, length caps, stray URLs rejected)
- Snippet mode (Mid) or fully bespoke (Unlimited), parallelizable across agents with ready-made briefs

**Sending**
- SMTP, Resend, SendGrid, Postmark, `.eml` export, dry-run, or the Gmail connector
- Parallel workers with a shared rate limiter, jitter, daily cap, exponential backoff
- **Atomic claims**: a recipient can never be sent twice, even with parallel workers or agents
- Crash-safe resume; ambiguous rows are held as `unknown`, never blindly resent
- Circuit breaker on auth failure or repeated errors
- Hard bounces auto-suppressed; suppression re-checked at send time

**Compliance guardrails**
- Real sends refused without `--yes`
- Unsubscribe route and postal address required for outreach (`List-Unsubscribe`, one-click header, footer added automatically)
- Credentials only via environment variables; the workspace is git-ignored

**Lifecycle**
- `followup` queues non-repliers for the next step; `suppress` imports opt-outs; `export` writes CSV results; `report` shows A/B variants and token savings

## Token-saving design

mailbatch keeps recipient records in its local SQLite workspace and shows the model only the information needed for the current step. Its token-saving workflow is built from these mailbatch mechanisms:

| mailbatch mechanism | How it works |
|---|---|
| Input-aware ingestion | Detects the input format and selects the matching parser |
| Compact recipient overview | `mb peek` reports counts, available fields, domain distribution, anomalies, and a small head/tail sample |
| On-demand record retrieval | Omitted records remain in the local workspace and can be fetched by handle with `mb retrieve` |
| Focused batch status | Completed batches collapse into a one-line digest; unresolved and problematic batches retain detail |
| File-based agent work | Agents receive a shared brief by file path and work only on their assigned batch files |
| Concise status output | Agents return compact summaries; the CLI reports counts instead of dumping recipient rows |
| Token accounting | `mb estimate` estimates the cost before a run; `mb savings` compares surfaced context with a naive baseline |

The implementation and practical rules are documented in [`skills/mailbatch/references/token-saving.md`](skills/mailbatch/references/token-saving.md).
## Layout

```
skills/mailbatch/
  SKILL.md              # the workflow Claude follows
  scripts/mb.py         # CLI
  scripts/mbcore/       # ingest, template, store, batching, sender, transports, estimate…
  references/           # modes, token saving, agents, templates, transports, compliance
  assets/               # example list, template, campaign.json
tests/                  # stdlib unittest, includes a real SMTP stub
```

## Responsible use

mailbatch is for mail you are entitled to send. You are responsible for consent, applicable law (CAN-SPAM, CASL, GDPR/PECR…), and sender authentication (SPF/DKIM/DMARC). See [`references/compliance.md`](skills/mailbatch/references/compliance.md).

## Develop

```bash
python3 -m unittest discover -s tests -v
```

## Demo

```
You:    Send this list in batches: leads.md  (1,240 rows)
Claude: Ingested 1,240 → 1,187 ok, 31 duplicates, 14 invalid, 8 typo domains (gmial.com…).
        [popup] Token budget · Content · Execution · Send behavior
You:    Least · Auto-fill · Parallel batches · Test then confirm
Claude: Rendered 1,187 (0 tokens). Test sent to you. Preview: "Quick question, Ada" …
You:    send
Claude: sent=1,181 failed=4 bounced=2 in 19m. Model tokens used ≈ 3.6k (naive ≈ 590k).
```

## FAQ

**Does Claude read my whole list?** No. It sees a compressed overview and fetches detail by handle (`mb retrieve invalid`).

**Can it send twice to the same person?** No. Rows are claimed atomically before sending, and ambiguous rows after a crash are held, not resent.

**Which provider should I use?** Anything SMTP/API (Gmail app password, SES, Resend, SendGrid, Postmark) costs 0 tokens per email. The Gmail connector works with no setup but costs tokens per email.

**Gmail limits?** About 500/day on personal accounts and 2,000/day on Workspace. Set `send.daily_cap`; remaining rows resume the next day.

**Is this for cold spam?** No. It enforces an unsubscribe route and postal address for outreach, honors a suppression list, and stops on repeated failures. You remain responsible for consent and local law.

## Roadmap

- Reply detection from Gmail to auto-mark `replied`
- Scheduled sends and multi-step sequences
- Bounce-webhook import for Resend/SendGrid/Postmark
- MX checks (optional `dnspython`)

Issues and PRs welcome; see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT
