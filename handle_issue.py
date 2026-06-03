#!/usr/bin/env python3
import argparse
import os
import shutil
import subprocess as sp
import sys
from pathlib import Path


def run(command, cwd=None):
    print(f"+ {' '.join(command)}", flush=True)
    sp.run(command, cwd=cwd, check=True)


def command_exists(name):
    return shutil.which(name) is not None


def parse_args():
    parser = argparse.ArgumentParser(
        description="Use Claude to fix a GitHub issue, push a branch, and create a PR."
    )
    parser.add_argument("repo", help="GitHub repo, for example owner/name")
    parser.add_argument("issue_number", help="GitHub issue number")
    parser.add_argument("title", help="Issue title")
    parser.add_argument("body", help="Issue body or instructions for Claude")
    parser.add_argument(
        "--workspace",
        default=str(Path.home() / "Documents" / "workspace"),
        help="Directory where repos should be cloned. Defaults to ~/Documents/workspace.",
    )
    parser.add_argument(
        "--base",
        default="main",
        help="Base branch to pull from and target for the PR. Defaults to main.",
    )
    parser.add_argument(
        "--branch",
        help="Branch name to create. Defaults to claude/issue-<issue_number>.",
    )
    parser.add_argument(
        "--no-pr",
        action="store_true",
        help="Push the branch but skip creating a GitHub PR.",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    if "/" not in args.repo:
        sys.exit("repo must look like owner/name")

    if not command_exists("git"):
        sys.exit("git is required but was not found on PATH")

    if not command_exists("claude"):
        sys.exit("claude is required but was not found on PATH")

    if not args.no_pr and not command_exists("gh"):
        sys.exit("gh is required to create a PR. Install GitHub CLI or pass --no-pr.")

    branch = args.branch or f"claude/issue-{args.issue_number}"
    workspace = Path(args.workspace).expanduser()
    repo_name = args.repo.split("/", 1)[1]
    repo_dir = workspace / repo_name

    if not repo_dir.exists():
        workspace.mkdir(parents=True, exist_ok=True)
        run(["git", "clone", f"git@github.com:{args.repo}.git", str(repo_dir)])

    run(["git", "fetch", "origin"], cwd=repo_dir)
    run(["git", "checkout", args.base], cwd=repo_dir)
    run(["git", "pull", "--ff-only", "origin", args.base], cwd=repo_dir)
    run(["git", "checkout", "-B", branch], cwd=repo_dir)

    prompt = f"Fix issue #{args.issue_number}: {args.title}\n\n{args.body}"
    run(["claude", "-p", prompt], cwd=repo_dir)

    run(["git", "add", "."], cwd=repo_dir)

    status = sp.run(
        ["git", "status", "--porcelain"],
        cwd=repo_dir,
        check=True,
        text=True,
        capture_output=True,
    )
    if not status.stdout.strip():
        sys.exit("Claude did not produce any file changes, so there is nothing to commit.")

    run(["git", "commit", "-m", f"Fix issue #{args.issue_number}"], cwd=repo_dir)
    run(["git", "push", "-u", "origin", branch, "--force-with-lease"], cwd=repo_dir)

    if not args.no_pr:
        run(
            [
                "gh",
                "pr",
                "create",
                "--title",
                f"Fix issue #{args.issue_number}: {args.title}",
                "--body",
                f"Closes #{args.issue_number}",
                "--base",
                args.base,
                "--head",
                branch,
            ],
            cwd=repo_dir,
        )


if __name__ == "__main__":
    main()
