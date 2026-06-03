#!/usr/bin/env python3
import argparse
import json
import os
import re
import shutil
import subprocess as sp
import sys
import urllib.error
import urllib.request
from pathlib import Path


SENSITIVE_PATHS = [
    re.compile(r"(^|/)\.env(\..*)?$"),
    re.compile(r"(^|/)\.npmrc$"),
    re.compile(r"(^|/)\.pypirc$"),
    re.compile(r"(^|/)id_rsa(\.pub)?$"),
    re.compile(r"(^|/).*\.pem$"),
    re.compile(r"(^|/).*\.key$"),
    re.compile(r"(^|/).*credentials.*\.(json|yml|yaml|toml|ini)$", re.I),
    re.compile(r"(^|/).*secret.*\.(json|yml|yaml|toml|ini|env)$", re.I),
]

SECRET_PATTERNS = [
    ("AWS access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("GitHub token", re.compile(r"gh[pousr]_[A-Za-z0-9_]{36,255}")),
    ("Slack token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("OpenAI API key", re.compile(r"sk-[A-Za-z0-9_-]{20,}")),
    ("Private key", re.compile(r"-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    (
        "Likely assigned secret",
        re.compile(
            r"(?i)(api[_-]?key|secret|token|password|passwd)\s*[:=]\s*['\"][^'\"\n]{12,}['\"]"
        ),
    ),
]


def run(command, cwd=None, capture=False, allow_error=False):
    print(f"+ {' '.join(command)}", file=sys.stderr, flush=True)
    result = sp.run(
        command,
        cwd=cwd,
        text=True,
        capture_output=True,
        stdin=sp.DEVNULL,
        check=False,
    )
    if not capture:
        if result.stdout:
            print(result.stdout, file=sys.stderr, end="")
        if result.stderr:
            print(result.stderr, file=sys.stderr, end="")
    if result.returncode != 0 and not allow_error:
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        raise sp.CalledProcessError(result.returncode, command)
    return result


def command_exists(name):
    return shutil.which(name) is not None


def clone_url(repo, https=False):
    if repo.startswith("http://") or repo.startswith("https://") or repo.startswith("git@"):
        return repo
    if https:
        return f"https://github.com/{repo}.git"
    return f"git@github.com:{repo}.git"


def repo_name(repo):
    clean = repo.rstrip("/").removesuffix(".git")
    return clean.split("/")[-1].split(":")[-1]


def ensure_repo(args):
    workspace = Path(args.workspace).expanduser()
    repo_dir = workspace / repo_name(args.repo)

    if not repo_dir.exists():
        workspace.mkdir(parents=True, exist_ok=True)
        run(["git", "clone", clone_url(args.repo, args.https_clone), str(repo_dir)])

    run(["git", "fetch", "origin", args.branch], cwd=repo_dir)
    run(["git", "fetch", "origin", args.before], cwd=repo_dir, allow_error=True)
    run(["git", "fetch", "origin", args.after], cwd=repo_dir, allow_error=True)
    run(["git", "checkout", "-B", args.branch, args.after], cwd=repo_dir)
    return repo_dir


def changed_files(repo_dir, before, after):
    result = run(
        ["git", "diff", "--name-status", before, after],
        cwd=repo_dir,
        capture=True,
    )
    files = []
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            files.append({"status": parts[0], "path": parts[-1]})
    return files


def diff_text(repo_dir, before, after, max_chars):
    result = run(
        ["git", "diff", "--unified=0", "--no-ext-diff", before, after],
        cwd=repo_dir,
        capture=True,
    )
    return result.stdout[:max_chars]


def scan_paths(files):
    findings = []
    for item in files:
        path = item["path"]
        for pattern in SENSITIVE_PATHS:
            if pattern.search(path):
                findings.append(
                    {
                        "type": "sensitive_path",
                        "severity": "high",
                        "path": path,
                        "message": f"Sensitive file path committed: {path}",
                    }
                )
                break
    return findings


def scan_added_lines(diff):
    findings = []
    current_file = None
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:]
            continue
        if not line.startswith("+") or line.startswith("+++"):
            continue
        added = line[1:]
        for name, pattern in SECRET_PATTERNS:
            if pattern.search(added):
                findings.append(
                    {
                        "type": "secret_pattern",
                        "severity": "critical",
                        "path": current_file,
                        "message": f"{name} found in added code",
                    }
                )
    return findings


def claude_prompt(kind, repo, branch, before, after, files, diff):
    file_list = "\n".join(f"- {item['status']} {item['path']}" for item in files)
    if kind == "code review":
        instructions = """Write a detailed, direct code review for the team.

Use this structure:
1. Start with "What changed" and describe the behavior/API/config changes in plain English.
2. Add "Overall assessment" with a clear stance: safe to merge, needs fixes, or risky.
3. Add "Findings" with actionable issues ordered by severity. For each issue, include file path, likely impact, and the exact fix.
4. Add "Suggested follow-up" with tests, docs, or deployment checks.

Be specific and descriptive. Do not be vague. If a change removes an endpoint, field, fallback, or safety check, call that out as a breaking/regression risk."""
    else:
        instructions = """Write a detailed documentation/update summary for the team.

Use this structure:
1. Start with "What changed" and explain the user-visible and developer-visible changes.
2. Add "Impact" and describe affected endpoints, DTO fields, config/env vars, and expected runtime behavior.
3. Add "Docs to update" with README/API docs/frontend notes that should change.
4. Add "Release note" as a short paragraph the team could paste into Slack or a changelog.

Be descriptive and concrete. Do not just repeat file names."""

    return f"""You are reviewing a git push.

Repository: {repo}
Branch: {branch}
Range: {before}..{after}

Changed files:
{file_list}

Diff:
{diff}

{instructions}"""


def run_claude(kind, args, files, diff):
    if not command_exists("claude"):
        return "Claude CLI was not found on PATH, so this section was skipped."
    prompt = claude_prompt(kind, args.repo, args.branch, args.before, args.after, files, diff)
    result = run(["claude", "-p", prompt], capture=True, allow_error=True)
    if result.returncode != 0:
        details = "\n".join(
            part.strip()
            for part in [result.stderr, result.stdout]
            if part and part.strip()
        )
        if details:
            return f"Claude failed while generating {kind}:\n{details[:1500]}"
        return fallback_summary(kind, files, diff)
    output = result.stdout.strip()
    return output or fallback_summary(kind, files, diff)


def fallback_summary(kind, files, diff):
    changed = ", ".join(item["path"] for item in files[:8]) or "no files"
    if kind == "code review":
        return (
            "Claude did not return a review. Fallback review: inspect the changed files "
            f"for regressions before merging. Changed files: {changed}."
        )
    return (
        "Claude did not return a documentation summary. Fallback summary: this push changed "
        f"{len(files)} file(s): {changed}."
    )


def post_to_slack(webhook_url, payload):
    text = render_slack_message(payload)
    request = urllib.request.Request(
        webhook_url,
        data=json.dumps({"text": text}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "n8n-git-push-review/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            response.read()
        print("Slack notification sent.", file=sys.stderr)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"Slack notification failed: HTTP {exc.code}: {body}", file=sys.stderr)
    except urllib.error.URLError as exc:
        print(f"Slack notification failed: {exc}", file=sys.stderr)


def post_to_discord(webhook_url, payload):
    if not webhook_url.startswith(("http://", "https://")):
        print(f"Discord notification skipped: invalid webhook URL {webhook_url!r}", file=sys.stderr)
        return

    webhook_url = webhook_url.replace("/slack", "").replace("/github", "")
    text = render_discord_message(payload)
    request = urllib.request.Request(
        webhook_url,
        data=json.dumps({"content": text}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "n8n-git-push-review/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            response.read()
        print("Discord notification sent.", file=sys.stderr)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"Discord notification failed: HTTP {exc.code}: {body}", file=sys.stderr)
    except urllib.error.URLError as exc:
        print(f"Discord notification failed: {exc}", file=sys.stderr)


def render_slack_message(payload):
    status = "blocked/reverted" if payload["violations"] else "reviewed"
    lines = [
        f"*Git push {status}*",
        f"Repo: `{payload['repo']}`",
        f"Branch: `{payload['branch']}`",
        f"Pusher: `{payload.get('pusher') or 'unknown'}`",
        f"Commit: `{payload['after'][:12]}`",
        f"Files changed: {len(payload['files'])}",
    ]
    if payload["violations"]:
        lines.append("*Security findings:*")
        for finding in payload["violations"][:10]:
            lines.append(f"- {finding['severity']}: {finding['message']}")
    if payload.get("review"):
        lines.append(f"*Code review:*\n{payload['review'][:2500]}")
    if payload.get("docs"):
        lines.append(f"*Documentation summary:*\n{payload['docs'][:1500]}")
    return "\n".join(lines)


def render_discord_message(payload):
    status = "blocked/reverted" if payload["violations"] else "reviewed"
    lines = [
        f"**Git push {status}**",
        f"Repo: `{payload['repo']}`",
        f"Branch: `{payload['branch']}`",
        f"Pusher: `{payload.get('pusher') or 'unknown'}`",
        f"Commit: `{payload['after'][:12]}`",
        f"Files changed: {len(payload['files'])}",
    ]
    if payload["violations"]:
        lines.append("**Security findings:**")
        for finding in payload["violations"][:10]:
            lines.append(f"- {finding['severity']}: {finding['message']}")
    if payload.get("review"):
        lines.append(f"**Code review:**\n{payload['review'][:2500]}")
    if payload.get("docs"):
        lines.append(f"**Documentation summary:**\n{payload['docs'][:1500]}")
    return "\n".join(lines)[:1900]


def revert_push(repo_dir, args):
    run(["git", "checkout", args.branch], cwd=repo_dir)
    run(["git", "reset", "--hard", args.before], cwd=repo_dir)
    run(["git", "push", "origin", f"HEAD:{args.branch}", "--force-with-lease"], cwd=repo_dir)


def parse_args():
    parser = argparse.ArgumentParser(
        description="Review a git push, detect sensitive files/secrets, notify Slack, and optionally revert."
    )
    parser.add_argument("--repo", required=True, help="Repo as owner/name or a git URL")
    parser.add_argument("--branch", required=True, help="Branch that received the push")
    parser.add_argument("--before", required=True, help="Commit SHA before the push")
    parser.add_argument("--after", required=True, help="Commit SHA after the push")
    parser.add_argument("--pusher", help="User who pushed the commit")
    parser.add_argument(
        "--workspace",
        default=str(Path.home() / "Documents" / "workspace"),
        help="Directory where repos should be cloned. Defaults to ~/Documents/workspace.",
    )
    parser.add_argument(
        "--slack-webhook",
        default=os.environ.get("SLACK_WEBHOOK_URL"),
        help="Slack incoming webhook URL. Can also be set with SLACK_WEBHOOK_URL.",
    )
    parser.add_argument(
        "--discord-webhook",
        default=os.environ.get("DISCORD_WEBHOOK_URL"),
        help="Discord incoming webhook URL. Can also be set with DISCORD_WEBHOOK_URL.",
    )
    parser.add_argument(
        "--revert-on-violation",
        action="store_true",
        help="Force the branch back to --before when sensitive content is detected.",
    )
    parser.add_argument(
        "--skip-claude",
        action="store_true",
        help="Skip Claude-generated documentation summary and code review.",
    )
    parser.add_argument(
        "--https-clone",
        action="store_true",
        help="Use HTTPS GitHub clone URLs instead of SSH for owner/name repos.",
    )
    parser.add_argument(
        "--max-diff-chars",
        type=int,
        default=50000,
        help="Maximum diff characters sent to Claude and scanned. Defaults to 50000.",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    if not command_exists("git"):
        sys.exit("git is required but was not found on PATH")

    repo_dir = ensure_repo(args)
    files = changed_files(repo_dir, args.before, args.after)
    diff = diff_text(repo_dir, args.before, args.after, args.max_diff_chars)
    violations = scan_paths(files) + scan_added_lines(diff)

    review = ""
    docs = ""
    if not args.skip_claude:
        review = run_claude("code review", args, files, diff)
        docs = run_claude("documentation summary", args, files, diff)

    reverted = False
    if violations and args.revert_on_violation:
        revert_push(repo_dir, args)
        reverted = True

    payload = {
        "repo": args.repo,
        "branch": args.branch,
        "before": args.before,
        "after": args.after,
        "pusher": args.pusher,
        "files": files,
        "violations": violations,
        "review": review,
        "docs": docs,
        "reverted": reverted,
    }

    if args.slack_webhook:
        post_to_slack(args.slack_webhook, payload)
    if args.discord_webhook:
        post_to_discord(args.discord_webhook, payload)

    print(json.dumps(payload, indent=2))

    if violations:
        sys.exit(2)


if __name__ == "__main__":
    main()
