# Template syntax

File: `.mailbatch/template.md` (path set in `campaign.json` → `template`).

```
---
subjects:                    # optional A/B(/C) subjects, assigned deterministically per recipient
  - Quick question, {{first_name|there}}
  - {{first_name|there}}, idea for {{company|your team}}
# or a single:  subject: Hello {{first_name|there}}
# format: text               # text | html | both (default both: multipart/alternative)
---
[[Hi|Hello|Hey]] {{first_name|there}},

{{#if snippet}}{{snippet}}

{{/if}}Body text. {{#unless company}}Are you the right person at your company?{{/unless}}

Best,
{{sender_name}}
```

| Syntax | Meaning |
|---|---|
| `{{var}}` | value; if empty and no fallback the recipient is **skipped** at render (never sends "Hi ,") |
| `{{var\|fallback}}` | fallback text when empty |
| `{{var\|title}}` `upper` `lower` `first` | filters, chainable: `{{name\|first\|title}}` |
| `{{#if var}}…{{else}}…{{/if}}` | conditional on non-empty |
| `{{#unless var}}…{{/unless}}` | inverse |
| `[[a\|b\|c]]` | spintax, deterministic per recipient + position (stable across re-renders) |
| `{{snippet}}` | the personalized line written by the model (Mid/Unlimited) |
| `{{unsubscribe_url}}` | from `compliance.unsubscribe_url` (supports `{{id}}`, `{{email}}` inside it) |

Available variables: every column in the input (normalised lowercase, spaces → `_`), `email`, `name`, `first_name`,
`last_name`, `id`, plus everything under `campaign.json` → `vars`.

Column aliases are normalised on ingest: `e-mail/mail → email`, `full name → name`, `organization/org → company`,
`title/position → role`, `surname → last_name`.

The unsubscribe line, postal address, `List-Unsubscribe` and `List-Unsubscribe-Post` headers are added automatically
at send time from `compliance.*`; do not put them in the template.

HTML is generated from the text (paragraphs, line breaks, autolinks, `**bold**`, escaped). For custom HTML set
`format: html` and write the HTML directly in the body.
