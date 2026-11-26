# Compliance and deliverability checklist

Not legal advice. Rules differ by country (CAN-SPAM, CASL, GDPR/PECR, etc.).

Before a real send:

1. **Lawful basis**: you have permission, a legitimate-interest basis that applies in the recipients' region, or it is genuine 1:1 correspondence.
2. **Identity**: accurate From name/address, honest subject line.
3. **Opt-out**: working unsubscribe route (`compliance.unsubscribe_mailto` or `unsubscribe_url`). mailbatch adds the footer and `List-Unsubscribe` headers (one-click headers when a URL is set).
4. **Postal address** in the footer for commercial mail (`compliance.postal_address`).
5. **Authentication**: SPF, DKIM and DMARC set up for the sending domain.
6. **Warm up** new domains: `--limit 20`, then raise `send.daily_cap` over days.
7. **Process opt-outs promptly**: `mb suppress add a@b.com` or `mb suppress import --file unsubscribes.csv`. Suppressed rows are re-checked at send time.
8. **Clean the list**: `ingest` flags invalid syntax, typo domains, role accounts, disposable domains, duplicates. Hard bounces are auto-suppressed.

`compliance.type`:
- `outreach` (default): unsubscribe route + postal address required (checked by `preflight`/`send`).
- `personal`: 1:1 style mail; set `require_unsubscribe` to `false` explicitly.

The built-in guardrails (confirmation gate, abort on repeated failures, caps) exist to prevent accidents.
They do not replace your own compliance responsibility.
