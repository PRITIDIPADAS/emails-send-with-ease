# Transports

Credentials are read **only from environment variables**. mailbatch never writes them to disk, and `.mailbatch/` is git-ignored.

| Transport | Env vars | Notes |
|---|---|---|
| `smtp` | `MB_SMTP_HOST`, `MB_SMTP_PORT` (587), `MB_SMTP_USER`, `MB_SMTP_PASS`, optional `MB_SMTP_SECURITY=starttls\|ssl\|none` | Attachments supported. Port 465 defaults to SSL. |
| `resend` | `RESEND_API_KEY` | JSON API, no attachments |
| `sendgrid` | `SENDGRID_API_KEY` | JSON API, no attachments |
| `postmark` | `POSTMARK_SERVER_TOKEN` | JSON API, no attachments |
| `eml` | none | Writes `.mailbatch/eml/*.eml`; import into any mail client. Nothing is sent. |
| `dryrun` | none | Full pipeline, no output; use to rehearse batching and rate limits |
| Gmail connector | none (Claude connector) | In-agent tool calls; costs tokens per email; use `mcp-queue` / `mark` |

Sender: `campaign.json` → `from` (`Name <addr@domain>`) or env `MB_FROM`.

## Common SMTP settings

- Gmail / Google Workspace: `smtp.gmail.com`, 587, an **app password** (2-step verification required). ~500/day personal, ~2000/day Workspace.
- Amazon SES: `email-smtp.<region>.amazonaws.com`, 587, SES SMTP credentials; verify the sending domain first.
- Microsoft 365: `smtp.office365.com`, 587, SMTP AUTH must be enabled for the mailbox.
- Mailgun/Brevo/SMTP2GO etc.: use their SMTP relay host and credentials.

## Behavior

- Rate limit is shared across workers: `--rate 60` = 60 emails/minute total, jittered.
- `--daily-cap N` counts today's UTC sends from the event log; remaining rows stay `ready` for tomorrow.
- Transient errors (4xx, timeouts, 429, 5xx): exponential backoff, up to `send.max_attempts`, then `failed` (retry with `mb retry-failed`).
- Permanent errors (5xx recipient refused, HTTP 4xx): `bounced` and auto-added to the suppression list.
- Auth errors, or 5 consecutive failures: the whole run aborts so a misconfiguration cannot burn your sender reputation.
- Crash mid-send: affected rows become `unknown` and are NOT resent unless you pass `--resend-unknown`.
