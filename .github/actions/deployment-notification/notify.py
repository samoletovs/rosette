"""Use original guard and upload evidence; never infer a newer deployment."""
from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping

from ops_message import Link, OpsMessage, send

LOG = logging.getLogger(__name__)
SHA = re.compile(r"[0-9a-f]{40}")


def build_message(evidence: Mapping[str, str]) -> OpsMessage:
    repo = evidence["GITHUB_REPOSITORY"]
    source = evidence.get("ALERT_SOURCE", "")
    run_url = f"https://github.com/{repo}/actions/runs/{evidence['GITHUB_RUN_ID']}"
    message = OpsMessage(
        title="rosette production deploy FAILED", status="failed",
        context=f"Production · {source}",
        facts=["The job failed before a successful production upload."],
        actions=["Open the run and read the failed step."],
        links=[Link("Open the run", run_url)],
    )
    if evidence.get("ALERT_UPLOAD_OUTCOME") == "success":
        message.facts = ["The production upload succeeded."]
        if evidence.get("ALERT_JOB_STATUS") == "success":
            message.title, message.status = "rosette production upload succeeded", "done"
            message.actions = []
            message.links.append(Link("Open rosette", "https://rosette.naurolabs.com"))
        else:
            message.title = "rosette upload succeeded; follow-up failed"
            message.facts.append("A step after the upload failed. Read its error in the run.")
        return message

    if (evidence.get("ALERT_GUARD_OUTCOME") != "failure"
            or evidence.get("ALERT_UPLOAD_OUTCOME") != "skipped"):
        return message

    message.title = "rosette production source check FAILED"
    message.facts = ["The production source check failed. This run did not upload."]
    checked = evidence.get("ALERT_CHECKED_SOURCE", "")
    current = evidence.get("ALERT_CURRENT_SOURCE", "")
    if (evidence.get("ALERT_SOURCE_STATE") != "obsolete"
            or not SHA.fullmatch(checked) or not SHA.fullmatch(current)
            or checked != source or checked == current):
        return message

    message.title, message.status = "rosette obsolete production upload refused", "attention"
    message.facts = [
        "The guard blocked an obsolete source. This run did not upload.",
        f"The default source at the guard was {current}.",
        "A successful newer production deployment is NOT VERIFIED.",
    ]
    message.actions = [
        "Check the newer production run and its upload result.",
        "If that run is missing or failed, recover production delivery.",
    ]
    message.links.append(Link("Open the newer source", f"https://github.com/{repo}/commit/{current}"))
    return message


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    text = build_message(os.environ).render()
    if os.environ.get("ALERT_DRY_RUN") == "true":
        LOG.info("Dry run; no message sent:\n%s", text)
        return 0
    token, chat = os.environ.get("NAURO_BOT_TOKEN", ""), os.environ.get("NAURO_CHAT_ID", "")
    if not token or not chat:
        LOG.error("Ops notification credentials are missing")
        return 1
    result = send(text, token=token, chat_id=chat)
    if not result.ok:
        LOG.error("Telegram did not accept the deployment notification: %s", result.detail)
        return 1
    LOG.info("Deployment notification sent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
