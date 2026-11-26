# Parallel agents

Use only for model work (writing personalization, connector sends). Launch all agents in a single message.

## Splitting

N batches, K agents: give agent i the contiguous range `ceil(N/K)*i+1 … ceil(N/K)*(i+1)`.
Each agent touches only its own batches, so there are no write conflicts (SQLite WAL + atomic claims anyway).

## Brief: personalization agent (static prefix first, variable part last)

```
You are a personalization writer for an email campaign. Work ONLY on the batches listed at the end.

STATIC INSTRUCTIONS (identical for every agent)
- Read <workdir>/campaign.json (field "brief": goal, tone, constraints, example). Do not ask questions.
- For each assigned batch N run, in order:
    python3 <skill>/scripts/mb.py --dir <workdir> personalize export --batch N --mode <snippet|bespoke>
  Read the .in.tsv it names. Write <workdir>/work/bNNN.out.jsonl, one JSON object per line:
    snippet mode : {"id": "...", "snippet": "<=40 words, 1-2 sentences"}
    bespoke mode : {"id": "...", "subject": "...", "body": "..."}
  then run:  python3 <skill>/scripts/mb.py --dir <workdir> personalize import <that file> --mode <mode>
- Use only facts present in the row. If a row has too little context, write a safe generic line or omit the row.
- Never output placeholders like [Name] or {{...}}. No URLs unless the brief allows them.
- If import reports rejects, fix those lines and re-import once.
- Do not print rows or emails in your reply.

FINAL REPLY FORMAT (one line only): agent<i> b<first>-<last>: imported=<n> rejected=<n>

ASSIGNMENT (variable part)
agent<i>, batches <first>-<last>, mode <mode>, workdir <workdir>
```

## Brief: Gmail-connector send agent

```
Send queued emails through the Gmail connector. Static rules: do not modify subject/body; never send a row twice.
For each assigned batch N:
  1. python3 <skill>/scripts/mb.py --dir <workdir> mcp-queue --batch N --yes   (add --draft for drafts)
  2. Read <workdir>/work/mcp_N.jsonl. For each line call mcp__Gmail__send_message with {to, subject, body}.
  3. After every ~25 sends: python3 <skill>/scripts/mb.py --dir <workdir> mark --ids <ids> --status sent
     On an error for a row: mark that id --status failed --error "<short reason>". Stop the batch after 5 consecutive errors.
FINAL REPLY (one line): agent<i> b<first>-<last>: sent=<n> failed=<n>
ASSIGNMENT: agent<i>, batches <first>-<last>, workdir <workdir>
```

## Reviewer agent (Unlimited mode)

```
Review a sample for quality. Run: python3 <skill>/scripts/mb.py --dir <workdir> retrieve batch:<N> --limit 10
then preview 5 of them with `preview --id <id>`. Flag: leftover placeholders, wrong or odd names, claims not
supported by the row, tone mismatch with campaign.json brief, broken unsubscribe footer.
FINAL REPLY: "ok" or a list of <=5 short issues with ids.
```

## Orchestrator behavior

- Do not read agents' work files. After agents return, run `MB status` and `MB render`.
- If an agent reports rejects, `MB retrieve import_rejects` for detail.
