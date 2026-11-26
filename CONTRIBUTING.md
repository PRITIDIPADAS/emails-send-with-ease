# Contributing

- Python 3.9+, **standard library only** in `skills/mailbatch/scripts/` (optional imports must degrade gracefully).
- Run `python3 -m unittest discover -s tests -v` before opening a PR; add a test for every behavior change.
- Never log or persist credentials. Transports read environment variables only.
- Keep CLI output compact: counts and handles, not rows. Every omitted detail needs a `retrieve` handle.
- `SKILL.md` is read by a model on every use: keep it short, put detail in `references/`.
