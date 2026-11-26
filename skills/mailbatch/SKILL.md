---
name: mailbatch
description: Send emails to a list of recipients in batches (mail merge, cold outreach, newsletters, announcements). Accepts a list in .md, .txt, .csv, .json, .xlsx or pasted text. Asks up front for token budget (least/mid/unlimited), template-fill vs personalized, sequential vs parallel batches vs parallel agents, and send behavior. Use whenever the user wants to email many people, send in batches, personalize at scale, or keep token usage low on a bulk email job.
---

# mailbatch

Bulk email with a hard separation: **scripts do the volume, the model does only the judgment.**
All state lives in SQLite (`.mailbatch/state.db`), so the model never holds the list in context,
nothing is ever sent twice, and any run can resume after a crash.

`MB` below means `python3 <this skill's dir>/scripts/mb.py` (stdlib only, Python 3.9+).

## Golden rules

1. **Never paste or Read the recipient list into context.** Ingest it with `mb ingest`, look at it with `mb peek`. Fetch detail only via `mb retrieve <handle>`.
2. **Never send without an explicit go-ahead.** The popup answer in step 3 is the go-ahead for the *mode*; the real send also needs the user's "send" choice (Q4) and `--yes`. Drafts-only needs no approval.
3. **Never hand-write per-email tool calls when a script can do it.** Use `mb send` (SMTP/API) whenever a transport is configured. Gmail-connector sends cost tokens per email, so use them only when nothing else is configured.
4. **Never invent recipient facts.** Personalization uses only columns present in the data or what the user gave.
5. Keep your own messages terse: counts and one-line digests, not row dumps.

## Workflow

### 1. Ingest and look (always)

```
MB init                      # creates .mailbatch/ (campaign.json, template.md, work/)
MB ingest <file|-> [more files]   # md/txt/csv/tsv/json/jsonl/xlsx/stdin; auto-detects shape
```
If the list was pasted in chat, write it to a file first (Write tool), then ingest the file.
`ingest` prints a compressed overview: counts, columns, top domains, anomalies (invalid, duplicates,
typo domains like `gmial.com`, role addresses, disposable domains) with `[mb retrieve ...]` handles.
Surface anomalies to the user in one line; offer `--fix-typos`, `--skip-role`, `--canon-gmail`.

### 2. Gather the minimum inputs (one message, not an interview)

Need: sender (`from`), what the email says (or a template the user gave), and a way to opt out.
Fill `.mailbatch/campaign.json` (`from`, `vars.sender_name`, `brief`, `compliance.*`). If the user gave a
template, save it as `.mailbatch/template.md` (syntax: `references/templates.md`). Run `MB doctor` to see
which transports are configured. Run `MB estimate` to get token numbers for the popup.

### 3. Options popup (AskUserQuestion, all four questions in ONE call)

Ask exactly these four. Put the real numbers from `mb estimate` and the list size in the text.

| Header | Question | Options (first = recommended) |
|---|---|---|
| Token budget | "How should I spend tokens on these {N} emails?" | **Least tokens** (~{least}k: scripts only, I never read the list) / **Mid tokens** (~{mid}k: I write a short line per recipient) / **Unlimited** (~{unl}k: bespoke email per recipient + QA pass) |
| Content | "How should each email be built?" | **Auto-fill template** (merge fields, spintax, A/B subjects) / **Personalized per recipient** (depth set by token budget: Least = only rows that have context data, Mid = every row, Unlimited = fully bespoke) |
| Execution | "How should the batches run?" | **Parallel batches** (script workers, fastest and free of tokens) / **Sequential batches** (one at a time, gentlest on rate limits) / **Parallel agents** (sub-agents per batch range; only worth it for Mid/Unlimited personalization or Gmail-connector sending) |
| Send behavior | "Sender `{from}`, {N} recipients, subject like “{sample subject}”. What now?" | **Send me a test, then I confirm** / **Auto-send after preview** (you approve the whole run now) / **Drafts / .eml only** (nothing is sent) |

If `AskUserQuestion` is unavailable (unattended run), use defaults: Least, Auto-fill, Parallel batches,
**Drafts only**, and say so at the top of the result.

Resolution rules (apply silently, mention only if it changes the outcome):
- Least + Personalized: personalize only rows whose data has a context column (`notes`, `company`, `role`, …), snippets ≤ 25 words.
- Parallel agents + Least + script transport: agents add ~6k tokens of startup each for no gain; use Parallel batches and tell the user in one line.
- Unlimited adds: A/B subject variants, a reviewer pass (step 6), and per-recipient bespoke bodies.
- Gmail connector sending: mention the daily limit (~500 personal, ~2000 Workspace) and set `send.daily_cap`.

### 4. Build the emails

Always first: `MB check` (template variables vs data), `MB plan` (batches, domain-spread), then by mode:

**Auto-fill (any budget):** `MB render` — zero tokens. Skipped rows (missing variable) are listed with a handle; add `{{var|fallback}}` or let them skip.

**Personalized line (Mid; Least on context rows):** for each batch N:
```
MB personalize export --batch N               # writes work/bNNN.in.tsv (compact)
# you: Read that one file, write work/bNNN.out.jsonl  -> {"id":"..","snippet":"1-2 sentences"} per line
MB personalize import work/bNNN.out.jsonl      # validates: no placeholders, length cap, no stray URLs
MB render                                      # merges {{snippet}} into the template
```
**Bespoke (Unlimited):** same, but `--mode bespoke` and each JSONL line is `{"id","subject","body"}`.
Rows without enough context: write a safe generic line or omit the row (its `{{#if snippet}}` block disappears).
For prompt structure and the sub-agent brief see `references/agents.md` (static instructions first so provider prompt caching hits).

### 5. Parallel execution

- **Parallel batches**: nothing to orchestrate. `MB send --workers 8 --rate 120` (shared limiter across workers).
- **Parallel agents**: split batch numbers across agents (e.g. 4 agents → batches 1-5, 6-10, …). Launch all agents in ONE message. Each agent runs steps for its own batches only, never reads other batches, and **replies with a single line** (`agent2 b6-10: imported=250 rejected=3`). Brief template in `references/agents.md`. Agents write files; the orchestrator never receives the content.
- **Sequential**: loop batches in order; after each, print only `MB status`.

### 6. Preview, test, QA

```
MB preview --nth 0            # one rendered email (shows footer + headers)
MB test-send --to <user's own address> [--transport ...]
```
Show the user the preview in chat (it is short). Unlimited mode: spawn one reviewer agent on a random 5% sample
(`mb retrieve batch:N --limit 10`), asking it to flag placeholders, tone drift, wrong names, claims not in the data.

### 7. Send (only after the Q4 choice)

```
MB preflight --transport smtp                      # compliance + sender sanity, any channel
MB send --transport smtp --batch all --workers 4 --rate 60 --daily-cap 400 --yes
```
Channels: `smtp`, `resend`, `sendgrid`, `postmark` (env vars, `references/transports.md`), `eml`, `dryrun`.
**Gmail connector** (no env vars configured): 
```
MB mcp-queue --batch N --yes        # claims rows, writes work/mcp_N.jsonl   (add --draft for drafts)
# for each line: mcp__Gmail__send_message {to, subject, body}  (or create_draft)
MB mark --ids id1,id2,... --status sent        # one call per ~25 sends, not per email
```
Drafts-only: `MB send --transport eml` or `mcp-queue --draft`.
`send` refuses without `--yes`, without an unsubscribe route + postal address (unless `compliance.type=personal`), and aborts on bad credentials or 5 consecutive failures.

### 8. Close out

`MB status` → `MB export --status failed --out failed.csv` if needed → `MB retry-failed` for transient failures
(bounces are auto-suppressed and never retried; `unknown` rows from a crash need `--resend-unknown` after the user checks the sent folder).
End with: counts, the failures handle, `MB savings`, and one next step (e.g. `mb followup --template followup.md --days 3`).

## Token discipline (applies to every mode)

Condensed from `references/token-saving.md` (Headroom-style context compression applied to mail jobs):
route by content type; crush don't dump (shape + anomalies + head/tail); cache originals behind retrieval handles;
only the live zone is shown (finished batches collapse to one line); share briefs by file path, not inline;
keep a stable prompt prefix for caching and put per-recipient data last; terse agent outputs (one JSON line);
never compress the user's own words or the template text. `MB savings` reports the measured effect.

## Safety and compliance

Bulk mail carries real-world consequences. Before a real send confirm the user has a lawful basis to email
these people, includes an unsubscribe route and sender identity, and is sending from a domain with SPF/DKIM.
Cold lists: start small (`--limit 20`), raise `daily_cap` gradually. Honor replies/unsubscribes with
`MB suppress add` / `MB suppress import --file`. Credentials only via environment variables, never in files.
Details: `references/compliance.md`.

## Command cheat sheet

`init ingest peek retrieve estimate check plan render preview personalize send test-send mcp-queue mark status retry-failed suppress followup export report savings preflight doctor` — each has `--help`.
