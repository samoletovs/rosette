"""Requirement-level regressions for original-cause and checkout-independent alerts."""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github" / "actions" / "deployment-notification"
WORKFLOW = ROOT / ".github" / "workflows" / "azure-static-web-apps-nice-water-04d37a403.yml"
sys.path.insert(0, str(ACTION))
SPEC = importlib.util.spec_from_file_location("deployment_notification", ACTION / "notify.py")
assert SPEC and SPEC.loader
notification = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(notification)
SOURCE, CURRENT = "a" * 40, "b" * 40


def evidence(**changes: str) -> dict[str, str]:
    return {
        "GITHUB_REPOSITORY": "example/project", "GITHUB_RUN_ID": "23",
        "ALERT_SOURCE": SOURCE, "ALERT_JOB_STATUS": "failure",
        "ALERT_GUARD_OUTCOME": "failure", "ALERT_UPLOAD_OUTCOME": "skipped",
        "ALERT_SOURCE_STATE": "obsolete", "ALERT_CHECKED_SOURCE": SOURCE,
        "ALERT_CURRENT_SOURCE": CURRENT, **changes,
    }


class TestDeploymentNotification(unittest.TestCase):
    def test_original_obsolete_refusal_keeps_missing_successor_actionable(self) -> None:
        message = notification.build_message(evidence())
        self.assertEqual(message.status, "attention")
        self.assertIn("obsolete", message.title)
        text = message.render()
        self.assertIn("This run did not upload", text)
        self.assertIn("NOT VERIFIED", text)
        self.assertIn("missing or failed, recover production delivery", text)
        self.assertIn(CURRENT, text)
        self.assertIn("/actions/runs/23", text)

    def test_metadata_error_followed_by_branch_advance_is_not_an_obsolete_refusal(self) -> None:
        message = notification.build_message(evidence(ALERT_SOURCE_STATE=""))
        self.assertEqual(message.status, "failed")
        self.assertIn("source check FAILED", message.title)
        self.assertNotIn("obsolete", message.render())

    def test_partial_or_mismatched_refusal_evidence_remains_failure(self) -> None:
        for change in (
            {"ALERT_CHECKED_SOURCE": ""}, {"ALERT_CHECKED_SOURCE": "c" * 40},
            {"ALERT_CURRENT_SOURCE": ""}, {"ALERT_CURRENT_SOURCE": SOURCE},
            {"ALERT_CURRENT_SOURCE": "not-a-sha"},
        ):
            with self.subTest(change=change):
                self.assertEqual(notification.build_message(evidence(**change)).status, "failed")

    def test_build_checkout_and_upload_failures_are_never_downgraded(self) -> None:
        for guard, upload in (("skipped", "skipped"), ("success", "failure"), ("failure", "failure")):
            with self.subTest(guard=guard, upload=upload):
                message = notification.build_message(evidence(
                    ALERT_GUARD_OUTCOME=guard, ALERT_UPLOAD_OUTCOME=upload,
                ))
                self.assertEqual(message.status, "failed")
                self.assertIn("deploy FAILED", message.title)

    def test_failed_cleanup_does_not_claim_a_successful_upload_failed(self) -> None:
        message = notification.build_message(evidence(ALERT_UPLOAD_OUTCOME="success"))
        self.assertEqual(message.status, "failed")
        self.assertIn("upload succeeded; follow-up failed", message.title)
        self.assertNotIn("deploy FAILED", message.render())

    def test_success_requires_upload_not_just_successful_job(self) -> None:
        for upload in ("skipped", "failure", ""):
            with self.subTest(upload=upload):
                self.assertNotEqual(notification.build_message(evidence(
                    ALERT_JOB_STATUS="success", ALERT_UPLOAD_OUTCOME=upload,
                )).status, "done")
        message = notification.build_message(evidence(
            ALERT_JOB_STATUS="success", ALERT_GUARD_OUTCOME="success", ALERT_UPLOAD_OUTCOME="success",
        ))
        self.assertEqual(message.status, "done")
        self.assertIn("production upload succeeded", message.title)

    def test_failed_success_notification_sends_once_and_never_sends_deploy_failed(self) -> None:
        values = evidence(
            ALERT_JOB_STATUS="success", ALERT_UPLOAD_OUTCOME="success",
            NAURO_BOT_TOKEN="synthetic", NAURO_CHAT_ID="synthetic",
        )
        with patch.dict(os.environ, values, clear=True), patch.object(
            notification, "send", return_value=SimpleNamespace(ok=False, detail="unavailable"),
        ) as send:
            self.assertEqual(notification.main(), 1)
        send.assert_called_once()
        self.assertIn("production upload succeeded", send.call_args.args[0])
        self.assertNotIn("deploy FAILED", send.call_args.args[0])

    def test_missing_credentials_are_visible_failure(self) -> None:
        with patch.dict(os.environ, evidence(), clear=True), patch.object(notification, "send") as send:
            self.assertEqual(notification.main(), 1)
        send.assert_not_called()

    def test_action_runs_without_workspace_checkout(self) -> None:
        values = {
            **os.environ, **evidence(ALERT_GUARD_OUTCOME="skipped"),
            "ALERT_DRY_RUN": "true", "GITHUB_WORKSPACE": str(ROOT / "checkout-does-not-exist"),
        }
        self.assertFalse(Path(values["GITHUB_WORKSPACE"]).exists())
        result = subprocess.run(
            [sys.executable, str(ACTION / "notify.py")], env=values,
            cwd=ACTION, capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("deploy FAILED", result.stderr)
        self.assertIn("/actions/runs/23", result.stderr)

    def test_failure_notification_and_landing_sync_conditions_preserve_visibility(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        alert = text.split("- name: Notify Telegram", 1)[1].split("- name:", 1)[0]
        landing = text.split("- name: Sync landing page order", 1)[1].split("run:", 1)[0]
        alert_condition = re.search(r"\n\s+if: ([^\n]+)", alert).group(1)
        landing_condition = re.search(r"\n\s+if: ([^\n]+)", landing).group(1)

        def permits(condition: str, upload: str, failed: bool) -> bool:
            replacements = {
                "always()": "True", "cancelled()": "False",
                "success()": str(not failed), "failure()": str(failed),
                "github.event_name": repr("push"), "steps.builddeploy.outcome": repr(upload),
                "&&": " and ", "||": " or ", "!": " not ",
            }
            for old, new in replacements.items():
                condition = condition.replace(old, new)
            return bool(eval(condition, {"__builtins__": {}}))  # Trusted workflow expression only.

        self.assertTrue(permits(alert_condition, "skipped", failed=True))  # Checkout failed.
        self.assertTrue(permits(landing_condition, "success", failed=True))  # Notification failed.
        self.assertFalse(permits(landing_condition, "failure", failed=True))
        self.assertEqual(text.count("- name: Notify Telegram"), 1)
        self.assertNotIn("continue-on-error", text)
        self.assertIn("steps.production_source.outputs.source_state", alert)
        self.assertIn("steps.production_source.outcome", alert)
        self.assertIn("steps.builddeploy.outcome", alert)
        self.assertRegex(alert, r"uses: samoletovs/rosette/.github/actions/deployment-notification@[0-9a-f]{40}")

    def test_remote_action_pin_matches_reviewed_local_notification_code(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        pins = set(re.findall(r"samoletovs/rosette/.github/actions/deployment-notification@([0-9a-f]{40})", text))
        self.assertEqual(len(pins), 1)
        for path in ACTION.iterdir():
            if not path.is_file():
                continue
            relative = path.relative_to(ROOT).as_posix()
            result = subprocess.run(
                ["git", "-C", str(ROOT), "show", f"{next(iter(pins))}:{relative}"],
                capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 0, relative)
            self.assertEqual(result.stdout.replace(b"\r\n", b"\n"), path.read_bytes().replace(b"\r\n", b"\n"))


if __name__ == "__main__":
    unittest.main()
