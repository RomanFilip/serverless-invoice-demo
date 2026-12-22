# Agent instructions

- Read `README.md` first. Default to explaining the steps; do not run AWS commands unless the user explicitly asks.
- Use only fictional invoice data. Never print or commit credentials, real endpoint URLs, local deployment configuration, generated PDFs, or benchmark results.
- Prefer running without access to AWS credentials. Have the user deploy and tear down the stack themselves. If AWS access is explicitly authorized, verify the intended account and region, and obtain separate confirmation before deploying, load testing, or deleting resources.
- For an agent-run smoke test, prefer short-lived permissions limited to invoking the demo Lambda. Keep the web UI bound to localhost.
- Report what you ran and what you did not verify.
