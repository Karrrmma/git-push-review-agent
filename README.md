# Git Push Review Agent

AI-assisted GitHub automation that reviews pushes for security risks and code quality, then reports to your team chat — and can autonomously fix issues and open pull requests.

Built as two focused, dependency-light Python tools (standard library only) designed to run from CI/CD or a webhook handler (e.g. n8n) on every push and issue.

---

## Why

Code review and secret-leak detection are easy to skip when you're moving fast. This agent automates both: every push gets scanned for leaked credentials and sensitive files, summarized into an actionable AI code review, and posted to Slack/Discord — with the option to automatically revert a push that leaks secrets.

## Tools

### `handle_push.py` — Push review, secret scanning & auto-revert
Runs on a push event and:
- **Diffs the push** between the `before` and `after` commit SHAs.
- **Scans for sensitive file paths** — `.env`, `.pem`, `.key`, `id_rsa`, `*credentials*`, `*secret*`, etc.
- **Scans added lines for secret patterns** — AWS access keys, GitHub tokens, Slack tokens, OpenAI keys, private keys, and generic `api_key=/secret=/token=` assignments.
- **Generates an AI code review and documentation summary** of the diff via the Claude CLI (gracefully falls back to a deterministic summary if the CLI isn't available).
- **Notifies Slack and/or Discord** with the findings, review, and file list.
- **Optionally auto-reverts** the branch to the pre-push state (`--force-with-lease`) when a security violation is detected.
- Exits non-zero on violations so CI can fail the build.

```bash
python3 handle_push.py \
  --repo owner/name \
  --branch main \
  --before <sha> --after <sha> \
  --pusher someuser \
  --discord-webhook "$DISCORD_WEBHOOK_URL" \
  --revert-on-violation
```

### `handle_issue.py` — Autonomous issue-to-PR agent
Takes a GitHub issue and:
- Clones/updates the repo and creates a `claude/issue-<n>` branch.
- Asks the Claude CLI to implement a fix from the issue title/body.
- Commits the changes and pushes the branch.
- Opens a pull request via the GitHub CLI (`gh`) targeting the base branch.

```bash
python3 handle_issue.py owner/name 42 "Fix login bug" "Users get a 500 when email is empty"
```

## How it fits a CI/CD or webhook flow

Both scripts are designed to be invoked by an orchestrator (n8n, GitHub Actions, or a small webhook server) that receives GitHub push/issue events and passes the relevant fields as arguments. The scripts do the heavy lifting; the orchestrator just routes events.

## Requirements

- **Python 3.8+** — no third-party packages (standard library only).
- **git** on PATH.
- **[Claude CLI](https://docs.anthropic.com/en/docs/claude-code)** (`claude`) — optional for `handle_push.py` (falls back if missing), required for `handle_issue.py`.
- **[GitHub CLI](https://cli.github.com/)** (`gh`) — required by `handle_issue.py` unless `--no-pr` is passed.

## Configuration

| Env var | Used by | Purpose |
|---------|---------|---------|
| `DISCORD_WEBHOOK_URL` | `handle_push.py` | Discord notifications |
| `SLACK_WEBHOOK_URL` | `handle_push.py` | Slack notifications |

All options can also be passed as CLI flags — run either script with `--help` for the full list.

## Security notes

- Secret scanning is heuristic (regex-based) — it catches common patterns but is not a substitute for a dedicated secrets scanner. Treat it as a fast first line of defense.
- `--revert-on-violation` rewrites branch history with `--force-with-lease`; use deliberately on branches where that's acceptable.

## License

MIT
