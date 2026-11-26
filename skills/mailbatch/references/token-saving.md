# Token-saving design

mailbatch is designed to keep recipient records out of the model's working context unless a specific task needs them. The list is ingested and managed locally, summaries expose only a small view, and individual records or groups can be retrieved by handle. Batch work moves through files rather than repeated messages containing full recipient data.

The approach is implemented inside mailbatch. It does not require a separate context-compression service.

## How the workflow limits context

### 1. Ingest and normalize once

`mb ingest` detects the input shape and selects a parser for JSON, JSONL, CSV, TSV, Markdown tables, key-value blocks, recipient lines, or Excel workbooks. It normalizes common field names, validates email addresses, identifies duplicates and common anomalies, and stores recipient records in the local SQLite workspace.

The model does not need to receive the full source list just to understand its size or quality.

### 2. Inspect a compact overview

`mb peek` presents a bounded summary rather than printing every recipient. The overview includes:

- Total recipient and status counts
- Available fields and their fill rates
- Common recipient domains
- Counts of invalid addresses, duplicates, likely domain typos, role addresses, and disposable addresses
- A small sample from the beginning and end of the list

The summary is character-bounded. Anomaly counts include retrieval handles so that the user or model can inspect a specific subset without expanding the entire list.

### 3. Retrieve only the details needed

Records omitted from the overview remain in the local SQLite workspace or its stored anomaly collections. Use `mb retrieve` with a supported handle to request a narrow subset:

```bash
mb retrieve invalid
mb retrieve duplicates
mb retrieve typos
mb retrieve domain:example.com
mb retrieve batch:3
mb retrieve id:abcd1234
```

Retrieval supports named groups, domains, batches, record IDs, and email addresses. Limits and offsets allow larger result sets to be read in portions. The overview is therefore a compact working view, not a destructive rewrite of the recipient list.

### 4. Keep batch status focused

`mb status` summarizes completed batches in a compact digest. Batches that are still open or contain failed, bounced, unknown, or in-progress records retain their status counts for follow-up. There is no need to repeatedly print records from batches that have already completed cleanly.

### 5. Move personalization work through files

For model-assisted personalization, mailbatch exports a compact TSV for the selected batch and validates the returned JSONL when it is imported:

```text
work/bNNN.in.tsv  ->  work/bNNN.out.jsonl
```

The exported data is limited to the columns needed for the task. Each agent is assigned a defined range of batches and is instructed not to print recipient rows or email bodies in its reply. The orchestrator can use the import counts and `mb status` without loading all agent output into its own context.

### 6. Reuse campaign and agent instructions by file

The campaign brief is stored in `campaign.json`; reusable agent instructions are stored in `references/agents.md`. Agents read these files by path instead of receiving repeated copies of the campaign context in every assignment. Each brief places the shared instructions before the batch-specific assignment.

The user's own template and campaign wording are treated as source material: mailbatch does not silently rewrite them as part of its context-management process.

### 7. Estimate before and account after

`mb estimate` compares the Least, Mid, and Unlimited modes and shows an approximate naive baseline. The estimate uses a rough conversion of four characters per token and fixed assumptions for setup, row size, personalization output, batches, and optional connector calls.

`mb savings` compares the characters surfaced by the CLI with the estimated naive baseline. It is an estimate, not a provider billing report: it excludes the model's own prose and personalization output, and actual tokenization varies by model and content.

## Implementation map

| Mechanism | Implementation |
|---|---|
| Input detection, parsing, and normalization | `scripts/mbcore/ingest.py` |
| Compact list summaries and handle retrieval | `scripts/mbcore/crush.py` |
| Persistent recipient state and cached anomaly collections | `scripts/mbcore/store.py` |
| Batch assignment and execution support | `scripts/mbcore/batching.py`, `scripts/mbcore/sender.py` |
| Token estimates and savings accounting | `scripts/mbcore/estimate.py` |
| Shared agent instructions and file-based assignments | `references/agents.md` |
| Command-line workflow | `scripts/mb.py` |

## Practical rules

1. Treat the recipient list as local data, not as a prompt to paste into context.
2. Start with `mb peek`; retrieve a specific subset only when the task needs it.
3. Export only the columns required for the current batch and personalization mode.
4. Run a script once per phase rather than creating one model or connector interaction per recipient whenever a configured transport can send the batch.
5. Prefer template variables, fallbacks, conditionals, spintax, and A/B subjects when they meet the user's needs without generating bespoke text for every person.
6. After a batch completes, use its digest and retrieve its records only when a problem needs investigation.
7. Treat token counts and savings as estimates, and state their assumptions.
