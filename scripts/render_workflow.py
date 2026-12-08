#!/usr/bin/env python3
"""Render `.github/workflows/pr-review.yml` deterministically from template and sources."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = ROOT / ".github" / "workflows" / "pr-review.yml.tmpl"
OUTPUT_PATH = ROOT / ".github" / "workflows" / "pr-review.yml"
CODE_PROMPT_PATH = ROOT / "prompts" / "code-review.md"
SECURITY_PROMPT_PATH = ROOT / "prompts" / "security-review.md"
VERDICT_GATE_PATH = ROOT / "scripts" / "verdict_gate.py"

FORBIDDEN_MARKERS = (
    "__AI_REVIEW_META_EOF__",
    "__AI_REVIEW_ROLE_PROMPT_EOF__",
    "__AI_REVIEW_PREPARE_EOF__",
    "__AI_REVIEW_GATE_EOF__",
)

META_SCRIPT = """import json
import os
import sys
import urllib.request
from datetime import datetime, timezone


def set_output(key: str, value: str) -> None:
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
        fh.write(f"{key}={value}\\n")


def append_summary(markdown: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(markdown.rstrip() + "\\n\\n")


repo = os.environ["GITHUB_REPOSITORY"]
event_name = os.environ["GITHUB_EVENT_NAME"]
api_key = os.environ.get("GEMINI_API_KEY", "").strip()
skip_no_key = os.environ.get("SKIP_IF_NO_API_KEY", "true").strip().lower() in ("true", "1", "yes")

if not api_key:
    msg = (
        f"GEMINI_API_KEY secret is not configured in {repo}. "
        f"Set it with: gh secret set GEMINI_API_KEY -R {repo}"
    )
    if skip_no_key:
        print(f"::warning::{msg}", file=sys.stderr)
        append_summary(
            "### AI Review Skipped (`GEMINI_API_KEY` missing)\\n\\n"
            f"`GEMINI_API_KEY` is not set in `{repo}`.\\n\\n"
            "Enable reviews by running:\\n```bash\\n"
            f"gh secret set GEMINI_API_KEY -R {repo}\\n"
            "```\\n"
        )
        set_output("should_run", "false")
        raise SystemExit(0)
    print(f"::error::{msg}", file=sys.stderr)
    raise SystemExit(1)

with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as fh:
    event = json.load(fh)

if event_name == "pull_request":
    pr = event["pull_request"]
    pr_number = str(pr["number"])
    head_sha = pr["head"]["sha"]
    head_repo = (pr.get("head", {}).get("repo") or {}).get("full_name", "")
    is_fork = head_repo != repo
elif event_name == "issue_comment":
    pr_number = str(event["issue"]["number"])
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/pulls/{pr_number}",
        headers={
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-review-workflows-meta",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        pr = json.loads(resp.read().decode("utf-8"))
    if pr.get("state") != "open":
        print(f"::notice::Skipping closed PR #{pr_number}", file=sys.stderr)
        set_output("should_run", "false")
        raise SystemExit(0)
    head_sha = pr["head"]["sha"]
    head_repo = (pr.get("head", {}).get("repo") or {}).get("full_name", "")
    is_fork = head_repo != repo
else:
    print(f"::warning::Unsupported event '{event_name}'", file=sys.stderr)
    set_output("should_run", "false")
    raise SystemExit(0)

if is_fork:
    print(f"::notice::Skipping fork PR #{pr_number} for secret protection.", file=sys.stderr)
    set_output("should_run", "false")
    raise SystemExit(0)

start_time = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
set_output("should_run", "true")
set_output("pr_number", pr_number)
set_output("head_sha", head_sha)
set_output("start_time", start_time)"""

PREPARE_PROMPT_SCRIPT = """import os
import secrets
import sys
from pathlib import Path

role_path = Path(os.environ["RUNNER_TEMP"]) / "role_prompt.md"
text = role_path.read_text(encoding="utf-8").strip()
text = text.replace("{HEAD_SHA}", os.environ["HEAD_SHA"])

workspace_root = os.path.realpath(".")
for candidate in (".github/review-instruction-additions.md", "review-instruction-additions.md"):
    full_path = os.path.realpath(candidate)
    try:
        if os.path.commonpath([workspace_root, full_path]) != workspace_root:
            continue
    except ValueError:
        continue
    if os.path.isfile(full_path):
        try:
            additions = Path(full_path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            print(f"::warning::Failed reading {candidate}: {exc}", file=sys.stderr)
            continue
        if additions:
            text = f"{text}\\n\\n## Repository-Specific Review Additions\\n\\n{additions}"
            break

delimiter = f"EOF_{secrets.token_hex(12)}"
while delimiter in text:
    delimiter = f"EOF_{secrets.token_hex(12)}"

with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
    fh.write(f"instructions<<{delimiter}\\n{text}\\n{delimiter}\\n")"""


def _indent_block(text: str, spaces: int = 10) -> str:
    prefix = " " * spaces
    lines = text.rstrip("\n").splitlines()
    return "\n".join(f"{prefix}{line}" if line else "" for line in lines)


def render_workflow_text() -> str:
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    code_prompt = CODE_PROMPT_PATH.read_text(encoding="utf-8")
    security_prompt = SECURITY_PROMPT_PATH.read_text(encoding="utf-8")
    verdict_gate = VERDICT_GATE_PATH.read_text(encoding="utf-8")

    for label, content in (
        ("META_SCRIPT", META_SCRIPT),
        ("PREPARE_PROMPT_SCRIPT", PREPARE_PROMPT_SCRIPT),
        ("prompts/code-review.md", code_prompt),
        ("prompts/security-review.md", security_prompt),
        ("scripts/verdict_gate.py", verdict_gate),
    ):
        for marker in FORBIDDEN_MARKERS:
            if marker in content:
                raise ValueError(f"{label} contains forbidden heredoc marker {marker}")

    header = "# GENERATED FILE — DO NOT EDIT DIRECTLY. Run: python3 scripts/render_workflow.py\n"
    replacements = {
        "          {{META_SCRIPT}}": _indent_block(META_SCRIPT),
        "          {{PREPARE_PROMPT_SCRIPT}}": _indent_block(PREPARE_PROMPT_SCRIPT),
        "          {{CODE_REVIEW_PROMPT}}": _indent_block(code_prompt),
        "          {{SECURITY_REVIEW_PROMPT}}": _indent_block(security_prompt),
        "          {{VERDICT_GATE_SCRIPT}}": _indent_block(verdict_gate),
    }

    rendered = template
    for placeholder, replacement in replacements.items():
        if placeholder not in rendered:
            raise ValueError(f"Placeholder {placeholder.strip()} missing from {TEMPLATE_PATH}")
        rendered = rendered.replace(placeholder, replacement)

    return header + rendered.rstrip("\n") + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Render pr-review.yml from template and sources")
    parser.add_argument("--check", action="store_true", help="Exit non-zero if pr-review.yml is out of date")
    args = parser.parse_args()

    rendered = render_workflow_text()
    if args.check:
        if not OUTPUT_PATH.is_file():
            print(f"Missing generated file: {OUTPUT_PATH}", file=sys.stderr)
            return 1
        current = OUTPUT_PATH.read_text(encoding="utf-8")
        if current != rendered:
            print(
                f"{OUTPUT_PATH} is out of date with template/prompts/scripts. "
                "Run: python3 scripts/render_workflow.py",
                file=sys.stderr,
            )
            return 1
        print(f"OK: {OUTPUT_PATH} matches rendered output.")
        return 0

    OUTPUT_PATH.write_text(rendered, encoding="utf-8")
    print(f"Wrote {OUTPUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
