import pathlib
import sys
import unittest
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import render_workflow  # noqa: E402
import verdict_gate  # noqa: E402


class ParseVerdictTests(unittest.TestCase):
    def test_parses_bold_and_backticked_verdicts(self) -> None:
        self.assertEqual(
            verdict_gate.parse_verdict("[Code Review]\n**Head SHA:** `abc`\n**Verdict:** `APPROVE`\n"),
            "APPROVE",
        )
        self.assertEqual(
            verdict_gate.parse_verdict("## 📋 Review Summary\n\n[Security Review]\n**Verdict:** REQUEST_CHANGES\n"),
            "REQUEST_CHANGES",
        )
        self.assertEqual(
            verdict_gate.parse_verdict("**Verdict: COMMENT**"),
            "COMMENT",
        )
        self.assertEqual(
            verdict_gate.parse_verdict("Verdict: request_changes"),
            "REQUEST_CHANGES",
        )

    def test_returns_none_when_missing_or_invalid(self) -> None:
        self.assertIsNone(verdict_gate.parse_verdict("Looks good overall."))
        self.assertIsNone(verdict_gate.parse_verdict("Verdict: MAYBE"))
        self.assertIsNone(verdict_gate.parse_verdict(None))


class RoleMatchingTests(unittest.TestCase):
    def test_matches_role_tags_without_collision(self) -> None:
        code_body = "## 📋 Review Summary\n\n[Code Review]\n**Verdict:** APPROVE"
        sec_body = "## 📋 Review Summary\n\n[Security Review]\n**Verdict:** REQUEST_CHANGES"

        self.assertTrue(verdict_gate.matches_role(code_body, "[Code Review]"))
        self.assertFalse(verdict_gate.matches_role(code_body, "[Security Review]"))
        self.assertTrue(verdict_gate.matches_role(sec_body, "[Security Review]"))
        self.assertFalse(verdict_gate.matches_role(sec_body, "[Code Review]"))
        self.assertTrue(verdict_gate.matches_role(code_body.lower(), "[Code Review]"))


class CriticalInlineCountTests(unittest.TestCase):
    def test_counts_only_leading_red_circle_comments(self) -> None:
        comments = [
            {"body": "🔴 Null pointer dereference in auth middleware."},
            {"body": "  🔴 Hardcoded API token committed in settings."},
            {"body": "🟠 Consider validating content type explicitly."},
            {"body": "🟡 Minor naming nit."},
            {"body": "🟢 Nice refactor! No 🔴 issues found here."},
            {"body": ""},
        ]
        self.assertEqual(verdict_gate.count_critical_inline(comments), 2)


class ReviewSelectionTests(unittest.TestCase):
    def test_selects_latest_matching_bot_review_for_sha_and_role(self) -> None:
        start_ts = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)
        reviews = [
            {
                "id": 101,
                "user": {"login": "github-actions[bot]", "type": "Bot"},
                "commit_id": "sha_old",
                "submitted_at": "2026-12-07T12:00:30Z",
                "body": "[Code Review]\n**Verdict:** REQUEST_CHANGES",
            },
            {
                "id": 102,
                "user": {"login": "github-actions[bot]", "type": "Bot"},
                "commit_id": "sha_cur",
                "submitted_at": "2026-12-07T11:55:00Z",
                "body": "[Code Review]\n**Verdict:** REQUEST_CHANGES",
            },
            {
                "id": 103,
                "user": {"login": "human-reviewer", "type": "User"},
                "commit_id": "sha_cur",
                "submitted_at": "2026-12-07T12:00:40Z",
                "body": "[Code Review]\n**Verdict:** REQUEST_CHANGES",
            },
            {
                "id": 104,
                "user": {"login": "github-actions[bot]", "type": "Bot"},
                "commit_id": "sha_cur",
                "submitted_at": "2026-12-07T12:00:45Z",
                "body": "[Security Review]\n**Verdict:** REQUEST_CHANGES",
            },
            {
                "id": 105,
                "user": {"login": "github-actions[bot]", "type": "Bot"},
                "commit_id": "sha_cur",
                "submitted_at": "2026-12-07T12:00:50Z",
                "body": "[Code Review]\n**Verdict:** APPROVE",
            },
        ]

        selected = verdict_gate.select_matching_review(
            reviews,
            role_tag="[Code Review]",
            head_sha="sha_cur",
            start_ts=start_ts,
        )
        self.assertIsNotNone(selected)
        self.assertEqual(selected["id"], 105)

    def test_select_fallback_comment_respects_role_and_time(self) -> None:
        start_ts = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)
        comments = [
            {
                "id": 1,
                "user": {"login": "github-actions[bot]", "type": "Bot"},
                "created_at": "2026-12-07T11:59:00Z",
                "body": "[Security Review]\n**Verdict:** APPROVE",
            },
            {
                "id": 2,
                "user": {"login": "github-actions[bot]", "type": "Bot"},
                "created_at": "2026-12-07T12:00:20Z",
                "body": "[Code Review]\n**Verdict:** APPROVE",
            },
            {
                "id": 3,
                "user": {"login": "github-actions[bot]", "type": "Bot"},
                "created_at": "2026-12-07T12:00:25Z",
                "body": "[Security Review]\n**Verdict:** REQUEST_CHANGES",
            },
        ]

        selected = verdict_gate.select_fallback_comment(
            comments,
            role_tag="[Security Review]",
            start_ts=start_ts,
        )
        self.assertIsNotNone(selected)
        self.assertEqual(selected["id"], 3)


class GateEvaluationTests(unittest.TestCase):
    def test_gate_rules(self) -> None:
        self.assertEqual(verdict_gate.evaluate_gate("REQUEST_CHANGES", 0, True)[0], True)
        self.assertEqual(verdict_gate.evaluate_gate("APPROVE", 1, True)[0], True)
        self.assertEqual(verdict_gate.evaluate_gate("APPROVE", 0, True)[0], False)
        self.assertEqual(verdict_gate.evaluate_gate("COMMENT", 0, True)[0], False)
        self.assertEqual(verdict_gate.evaluate_gate(None, 0, True)[0], False)
        self.assertEqual(verdict_gate.evaluate_gate("REQUEST_CHANGES", 3, False)[0], False)


class WorkflowRenderTests(unittest.TestCase):
    def test_rendered_workflow_is_in_sync_and_safe(self) -> None:
        rendered = render_workflow.render_workflow_text()
        current = (ROOT / ".github" / "workflows" / "pr-review.yml").read_text(encoding="utf-8")
        template_text = (ROOT / ".github" / "workflows" / "pr-review.yml.tmpl").read_text(encoding="utf-8")
        caller_text = (ROOT / "templates" / "caller-ai-review.yml").read_text(encoding="utf-8")
        self.assertEqual(current, rendered, "Run python3 scripts/render_workflow.py to sync pr-review.yml")
        self.assertNotIn("pull_request_target", template_text)
        self.assertNotIn("pull_request_target", caller_text)
        self.assertNotIn("secrets: inherit", rendered)
        self.assertNotIn("secrets: inherit", caller_text)
        self.assertIn("ai-review-${{ github.repository }}", rendered)
        self.assertIn("[AI Review]", rendered)
        self.assertIn('default: "flex"', template_text)
        self.assertIn('default: "sparse"', template_text)


if __name__ == "__main__":
    unittest.main()
