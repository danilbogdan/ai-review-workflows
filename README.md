# ai-review-workflows

Reusable GitHub Actions workflow for automated **Code Review** + **Security Review** on Pull Requests using Google Gemini (`derailed-dash/gemini-review-action`, pinned by commit SHA).

## What It Runs

Every qualifying PR runs two independent parallel jobs:

1. **`AI Code Review` (`[Code Review]`)** — correctness, architecture, invariants, tests/hygiene, and compliance with `AGENTS.md` / repo rules. Tracks prior `[Code Review]` threads and ignores `[Security Review]` comments.
2. **`AI Security Review` (`[Security Review]`)** — dedicated threat-model pass (secrets, injection/XSS/SSRF/traversal, auth/isolation, GitHub Actions supply-chain risks) with comment history disabled so it always evaluates from scratch.

Both jobs emit OpenMA-style summaries (`Head SHA`, `Verdict: APPROVE | REQUEST_CHANGES | COMMENT`, `Scope`, and explicit `Verification & Limits`), plus inline diff comments. When `fail_on_critical` is `true` (default), a post-review gate turns the job check red if `Verdict == REQUEST_CHANGES` or any inline comment in that review has Critical (`🔴`) severity.

## Quickstart (Add to Any Repository)

### 1. Copy the caller workflow
Create `.github/workflows/ai-review.yml` in the target repo from [`templates/caller-ai-review.yml`](templates/caller-ai-review.yml):

```yaml
name: AI Review

on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]
  issue_comment:
    types: [created]

jobs:
  ai-review:
    if: |
      (
        github.event_name == 'pull_request' &&
        !github.event.pull_request.draft &&
        github.event.pull_request.head.repo.full_name == github.repository &&
        github.event.pull_request.user.type != 'Bot'
      ) || (
        github.event_name == 'issue_comment' &&
        github.event.issue.pull_request &&
        startsWith(github.event.comment.body, '/gemini-review') &&
        contains(fromJSON('["OWNER", "MEMBER", "COLLABORATOR"]'), github.event.comment.author_association)
      )
    permissions:
      contents: read
      pull-requests: write
      issues: write
      statuses: write
      checks: write
    uses: danilbogdan/ai-review-workflows/.github/workflows/pr-review.yml@v1
    secrets:
      GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
```

> **Note:** Always declare `permissions:` and pass `GEMINI_API_KEY` explicitly in the caller workflow (`secrets: inherit` is unreliable across repos on personal GitHub accounts).

### 2. Set the API key secret
```bash
gh secret set GEMINI_API_KEY -R <owner>/<repo>
```

If `GEMINI_API_KEY` is not yet set and `skip_if_no_api_key: true` (default), the workflow logs a warning with setup instructions and passes cleanly without breaking PRs.

### 3. Re-trigger manually on a PR
Comment `/gemini-review` on an open internal PR (only `OWNER`, `MEMBER`, or `COLLABORATOR` comments trigger runs, and fork PRs are skipped). On `/gemini-review` runs, per-role commit statuses `ai-review / code` and `ai-review / security` are updated on the PR head commit.

## Workflow Inputs

| Input | Type | Default | Purpose |
| :--- | :--- | :--- | :--- |
| `gemini_model` | string | `"gemini-4-hydrogen"` | Gemini model ID |
| `language` | string | `"English (US)"` | Language for review output |
| `service_tier` | string | `"standard"` | `"standard"` or `"flex"` (50% off, higher latency) |
| `thinking_level` | string | `""` | Override thinking level (`""` lets pre-flight router decide) |
| `security_review` | boolean | `true` | Enable parallel `AI Security Review` job |
| `fail_on_critical` | boolean | `true` | Fail job check on `REQUEST_CHANGES` or `🔴` inline comments |
| `skip_if_no_api_key` | boolean | `true` | Skip cleanly with warning when `GEMINI_API_KEY` is missing |
| `diff_exclude_patterns` | string | `""` | Comma-separated globs excluded from PR diff review |
| `context_exclude_patterns` | string | `""` | Comma-separated globs excluded from codebase context |
| `extra_context_files` | string | `""` | Comma-separated files always attached to context |
| `context_mode` | string | `"auto"` | `"auto"`, `"full"`, `"sparse"`, or `"diff_only"` |
| `enable_preflight_router` | boolean | `true` | Enable Decisions API pre-flight routing & `.agents/skills/` injection |
| `skip_inline_suggestions` | boolean | `true` | Skip re-review on commits created by applying UI inline suggestions |

## Repository Customization

- `AGENTS.md` / `.agents/AGENTS.md` and `.agents/skills/` are auto-loaded by `gemini-review-action`.
- Optional `.github/review-instruction-additions.md` (or root `review-instruction-additions.md`) in the caller repo is automatically appended to both reviewers' instructions.

## Development (This Repo)

`.github/workflows/pr-review.yml` is generated from `.github/workflows/pr-review.yml.tmpl`, `prompts/*.md`, and `scripts/verdict_gate.py`:

```bash
python3 scripts/render_workflow.py
python3 scripts/render_workflow.py --check
python3 -m unittest discover -s tests -v
```
