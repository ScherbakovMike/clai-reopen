# Security policy

## Supported versions

Security fixes go into the latest release. Please update before reporting.

## Reporting a vulnerability

Please **don't open a public issue** for a security problem. Instead, report it privately:

- through GitHub: **Security → Report a vulnerability** on this repository, or
- by email to [scherbakov.mike@gmail.com](mailto:scherbakov.mike@gmail.com) with "clai-reopen security"
  in the subject.

Include what you found, how to reproduce it, and which version and OS you used. You'll get a reply
within a week. Once a fix is released, you'll be credited in the release notes if you wish.

## What clai-reopen does, for context

- It reads the session files of Claude Code, Codex and Antigravity on your machine and in your WSL
  distros, and stores a small state file (session ids, folders, titles, timestamps).
- It starts terminals that run each CLI's resume command for a validated session id. Folder names
  and titles are passed as arguments or quoted, never run as shell code.
- It writes to Claude Code's `settings.json` only when you install the optional tracking hook, with a
  backup first.
- It makes no network connections.
