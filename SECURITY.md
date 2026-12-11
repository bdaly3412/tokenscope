# Security policy

## Supported versions

Only the latest release receives fixes.

## Reporting a vulnerability

Please **do not open a public issue**. Use GitHub's private reporting instead: the repository's **Security** tab, then **Report a vulnerability**. Include the version, your OS and Hermes version, and the steps to reproduce.

You should get a reply within 7 days. Once a fix ships, the report is credited in the changelog unless you ask otherwise.

## Scope

TokenScope's promises, so you know what counts as a vulnerability:

- It opens **no network connections** and sends no data anywhere.
- It **never stores** prompt text, response text, tool output text or credentials in its ledger.
- It **never changes** a Hermes request, response, route or setting, and never writes `config.yaml`.
- It **never executes** code from the repositories it reads: no `git` subprocess and no shell.
- The dashboard route is read-only and goes through Hermes' own dashboard authentication.
- Files are written only under `<hermes home>/tokenscope/`, `<profile>/tokenscope/`, and `.hermes-handoff/` in the chat's working folder.

A breach of any of these is in scope. The design notes and known open items are in [docs/threat-model.md](docs/threat-model.md).

Out of scope: anyone who already has write access to your Hermes home or user account. A local process with your permissions can already read the same Hermes files TokenScope reads.
