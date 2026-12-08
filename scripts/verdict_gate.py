#!/usr/bin/env python3
"""Post-review verdict gate for reusable AI PR review jobs.

Inspects GitHub PR reviews (or fallback issue comments) created by this job on
the current HEAD_SHA after START_TIME, summarizes the verdict into
GITHUB_STEP_SUMMARY, optionally sets a commit status on issue_comment runs,
and exits non-zero if fail_on_critical is enabled and a blocker was raised.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

_VERDICT_RE = re.compile(
    r"(?:^|\n)\s*(?:\*\*|__)?Verdict:?(?:\*\*|__)?\s*[`*]*(APPROVE|REQUEST_CHANGES|COMMENT)\b",
    re.IGNORECASE,
)


def parse_iso_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_verdict(body: str | None) -> str | None:
    if not body:
        return None
    match = _VERDICT_RE.search(body)
    if not match:
        return None
    return match.group(1).upper()


def matches_role(body: str | None, role_tag: str) -> bool:
    if not body or not role_tag:
        return False
    return role_tag.lower() in body.lower()


def is_bot_author(item: dict) -> bool:
    user = item.get("user") or {}
    login = str(user.get("login") or "").lower()
    user_type = str(user.get("type") or "").lower()
    return login == "github-actions[bot]" or login.endswith("[bot]") or user_type == "bot"


def count_critical_inline(comments: list[dict]) -> int:
    count = 0
    for c in comments:
        body = (c.get("body") or "").lstrip()
        if body.startswith("🔴"):
            count += 1
    return count


def select_matching_review(
    reviews: list[dict],
    *,
    role_tag: str,
    head_sha: str,
    start_ts: datetime,
    skew_seconds: int = 10,
) -> dict | None:
    cutoff = start_ts - timedelta(seconds=skew_seconds)
    matches: list[tuple[datetime, int, dict]] = []
    for rev in reviews:
        if not is_bot_author(rev):
            continue
        if head_sha and rev.get("commit_id") != head_sha:
            continue
        submitted = parse_iso_timestamp(rev.get("submitted_at"))
        if submitted is None or submitted < cutoff:
            continue
        if not matches_role(rev.get("body"), role_tag):
            continue
        matches.append((submitted, int(rev.get("id") or 0), rev))
    if not matches:
        return None
    matches.sort(key=lambda item: (item[0], item[1]))
    return matches[-1][2]


def select_fallback_comment(
    issue_comments: list[dict],
    *,
    role_tag: str,
    start_ts: datetime,
    skew_seconds: int = 10,
) -> dict | None:
    cutoff = start_ts - timedelta(seconds=skew_seconds)
    matches: list[tuple[datetime, int, dict]] = []
    for comment in issue_comments:
        if not is_bot_author(comment):
            continue
        created = parse_iso_timestamp(comment.get("created_at"))
        if created is None or created < cutoff:
            continue
        if not matches_role(comment.get("body"), role_tag):
            continue
        matches.append((created, int(comment.get("id") or 0), comment))
    if not matches:
        return None
    matches.sort(key=lambda item: (item[0], item[1]))
    return matches[-1][2]


def filter_fallback_inline_comments(
    pr_comments: list[dict],
    *,
    head_sha: str,
    start_ts: datetime,
    skew_seconds: int = 10,
) -> list[dict]:
    cutoff = start_ts - timedelta(seconds=skew_seconds)
    matched: list[dict] = []
    for comment in pr_comments:
        if not is_bot_author(comment):
            continue
        if head_sha and comment.get("commit_id") != head_sha:
            continue
        created = parse_iso_timestamp(comment.get("created_at"))
        if created is None or created < cutoff:
            continue
        matched.append(comment)
    return matched


def evaluate_gate(
    verdict: str | None,
    critical_count: int,
    fail_on_critical: bool,
) -> tuple[bool, str]:
    if not fail_on_critical:
        return False, "fail_on_critical is disabled; check stays informational."
    reasons: list[str] = []
    if verdict == "REQUEST_CHANGES":
        reasons.append("Verdict is REQUEST_CHANGES")
    if critical_count > 0:
        reasons.append(f"{critical_count} Critical (🔴) inline finding(s)")
    if reasons:
        return True, "; ".join(reasons)
    return False, f"Passed (Verdict: {verdict or 'unspecified'}, Critical inline: 0)"


def _api_request(
    url: str,
    token: str,
    *,
    method: str = "GET",
    payload: dict | None = None,
    timeout: int = 20,
) -> tuple[int, object]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ai-review-workflows-verdict-gate",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub API {method} {url} failed with HTTP {exc.code}: {body}") from exc


def _api_paginate(base_url: str, token: str, *, timeout: int = 20) -> list[dict]:
    items: list[dict] = []
    page = 1
    sep = "&" if "?" in base_url else "?"
    while True:
        url = f"{base_url}{sep}per_page=100&page={page}"
        _, data = _api_request(url, token, timeout=timeout)
        if not isinstance(data, list) or not data:
            break
        items.extend(data)
        if len(data) < 100:
            break
        page += 1
    return items


def _append_summary(markdown: str) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return
    try:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(markdown.rstrip() + "\n\n")
    except OSError as exc:
        print(f"::warning::Could not write GITHUB_STEP_SUMMARY: {exc}", file=sys.stderr)


def _post_commit_status(
    *,
    repo: str,
    head_sha: str,
    token: str,
    context: str,
    state: str,
    description: str,
    target_url: str | None = None,
) -> None:
    payload: dict[str, str] = {
        "state": state,
        "context": context,
        "description": description[:140],
    }
    if target_url:
        payload["target_url"] = target_url
    try:
        _api_request(
            f"https://api.github.com/repos/{repo}/statuses/{head_sha}",
            token,
            method="POST",
            payload=payload,
        )
    except RuntimeError as exc:
        print(f"::warning::Could not post commit status '{context}': {exc}", file=sys.stderr)


def main() -> int:
    token = os.environ.get("GH_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    pr_number = os.environ.get("PR_NUMBER", "").strip()
    head_sha = os.environ.get("HEAD_SHA", "").strip()
    role_tag = os.environ.get("ROLE_TAG", "").strip()
    status_context = os.environ.get("STATUS_CONTEXT", "").strip() or "ai-review"
    start_ts = parse_iso_timestamp(os.environ.get("START_TIME", ""))
    fail_on_critical = os.environ.get("FAIL_ON_CRITICAL", "true").strip().lower() in ("true", "1", "yes")
    event_name = os.environ.get("EVENT_NAME", "").strip()

    if not token or not repo or not pr_number or not head_sha or not role_tag or start_ts is None:
        print("::error::Missing required environment variables for verdict_gate.py", file=sys.stderr)
        return 1

    reviews = _api_paginate(f"https://api.github.com/repos/{repo}/pulls/{pr_number}/reviews", token)
    matched_review = select_matching_review(reviews, role_tag=role_tag, head_sha=head_sha, start_ts=start_ts)

    body = ""
    review_url = ""
    critical_count = 0
    source_kind = ""

    if matched_review is not None:
        source_kind = "PR Review"
        body = matched_review.get("body") or ""
        review_url = matched_review.get("html_url") or ""
        review_comments = _api_paginate(
            f"https://api.github.com/repos/{repo}/pulls/{pr_number}/reviews/{matched_review['id']}/comments",
            token,
        )
        critical_count = count_critical_inline(review_comments)
    else:
        issue_comments = _api_paginate(f"https://api.github.com/repos/{repo}/issues/{pr_number}/comments", token)
        fallback = select_fallback_comment(issue_comments, role_tag=role_tag, start_ts=start_ts)
        if fallback is not None:
            source_kind = "Fallback Issue Comment"
            body = fallback.get("body") or ""
            review_url = fallback.get("html_url") or ""
            pr_comments = _api_paginate(f"https://api.github.com/repos/{repo}/pulls/{pr_number}/comments", token)
            matched_inline = filter_fallback_inline_comments(
                pr_comments,
                head_sha=head_sha,
                start_ts=start_ts,
            )
            critical_count = count_critical_inline(matched_inline)

    if not source_kind:
        note = (
            f"### {role_tag} Gate\n\n"
            f"- **Head SHA:** `{head_sha}`\n"
            f"- **Result:** Skipped / no new review posted (for example, `skip_inline_suggestions` or excluded diff paths).\n"
        )
        _append_summary(note)
        print(f"No new review posted for {role_tag} on {head_sha[:7]}; passing gracefully.")
        return 0

    verdict = parse_verdict(body)
    should_fail, reason = evaluate_gate(verdict, critical_count, fail_on_critical)

    link_md = f"[View review]({review_url})" if review_url else "N/A"
    gate_badge = f"FAIL — {reason}" if should_fail else f"PASS — {reason}"
    _append_summary(
        f"### {role_tag} Gate\n\n"
        f"| Field | Value |\n"
        f"| :--- | :--- |\n"
        f"| **Head SHA** | `{head_sha}` |\n"
        f"| **Source** | {source_kind} ({link_md}) |\n"
        f"| **Verdict** | `{verdict or 'UNSPECIFIED'}` |\n"
        f"| **Critical (`🔴`) Inline Comments** | {critical_count} |\n"
        f"| **Gate (`fail_on_critical={str(fail_on_critical).lower()}`)** | {gate_badge} |\n"
    )

    if event_name != "pull_request":
        status_state = "failure" if should_fail else "success"
        desc = f"{role_tag} {verdict or 'DONE'}: {reason}"
        _post_commit_status(
            repo=repo,
            head_sha=head_sha,
            token=token,
            context=status_context,
            state=status_state,
            description=desc,
            target_url=review_url or None,
        )

    if should_fail:
        print(f"::error::{role_tag} blocked on {head_sha[:7]}: {reason}", file=sys.stderr)
        return 1

    print(f"{role_tag} gate passed on {head_sha[:7]}: {reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
