# Token saving: Headroom ideas applied to email jobs

[Headroom](https://github.com/headroomlabs-ai/headroom) is an open-source context-compression layer for AI agents.
mailbatch borrows its ideas and implements the mail-specific equivalents locally, with no dependency on Headroom.

| Headroom idea | In mailbatch | Where |
|---|---|---|
| **ContentRouter**: detect input type, send to the right compressor | `ingest` sniffs JSON/JSONL/CSV/TSV/Markdown table/key-value blocks/bullets/prose and picks the parser | `mbcore/ingest.py` |
| **SmartCrusher**: keep errors, outliers, first/last items; drop the rest | `peek` shows shape, column fill rates, top domains, anomalies, head/tail only | `mbcore/crush.py` |
| **CCR (compress-cache-retrieve)**: originals cached, model fetches on demand | Everything omitted sits in SQLite behind handles: `mb retrieve invalid`, `duplicates`, `failed`, `domain:x.com`, `batch:N`, `id:abcd1234` | `crush.retrieve` |
| **Live-zone compression**: compress only new content | `status` collapses finished batches to `batches done=N` and prints detail only for batches with problems | `crush.batch_digest` |
| **Stable prefix / CacheAligner**: keep the prefix byte-identical for provider caching | Agent briefs put static instructions first and per-recipient data last; briefs are files, identical for every agent | `references/agents.md` |
| **SharedContext**: pass compressed context between agents | Campaign brief lives in `campaign.json`; agents read it by path instead of receiving it inline N times | `campaign.json` |
| **Verbosity steering**: terse outputs | Agents must return one line; CLI prints counts, never rows (unless asked) | `agents.md`, CLI |
| **Output savings estimation** | `mb estimate` before the run, `mb savings` after (tokens the CLI surfaced vs a naive baseline) | `mbcore/estimate.py` |
| **Selective scope**: leave user messages alone | The user's template text and brief are never rewritten or compressed | by design |

## Practical rules

1. The list is data, not context. Ingest, peek, retrieve by handle.
2. Per-recipient LLM work goes through files (`work/bNNN.in.tsv` → `bNNN.out.jsonl`), validated by script on import.
3. Export only needed columns, truncate cells to 140 chars, cap to 8 columns.
4. One CLI call per phase (`render`, `send`), not per email. Connector sends are the only per-email calls, so batch the `mark` calls.
5. Spintax, conditionals, fallbacks and A/B subjects give variety at zero tokens; reach for the model only for genuinely per-person content.
6. Do not re-read earlier batches. A finished batch is one line.
7. Estimates are ~4 chars/token and approximate. `mb savings` excludes the model's own prose.
