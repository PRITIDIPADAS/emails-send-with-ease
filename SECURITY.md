# Security policy

Report vulnerabilities privately via GitHub's "Report a vulnerability" (Security tab), not public issues.

Design notes: credentials are read from environment variables only and never written to disk; the `.mailbatch/`
workspace (recipient data, state) is git-ignored by default; real sends require an explicit `--yes`.
