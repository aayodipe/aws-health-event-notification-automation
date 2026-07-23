"""
Maintenance automation runner.

Invoked by EventBridge Scheduler exactly at the start of a scheduled
maintenance window. Runs your automated response — by default an SSM
Automation document if SSM_DOCUMENT is configured, otherwise the inline
`run_custom_actions` hook — then reports the outcome to email + Teams.
"""

import json
import logging
import os
import subprocess
import tempfile
import urllib.request
from datetime import datetime, timezone

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

sns = boto3.client("sns")
ssm = boto3.client("ssm")
ddb = boto3.resource("dynamodb")

TABLE = ddb.Table(os.environ["EVENTS_TABLE"])
TOPIC_ARN = os.environ["SNS_TOPIC_ARN"]
WEBHOOK_PARAM = os.environ["TEAMS_WEBHOOK_PARAM"]
SSM_DOCUMENT = os.environ.get("SSM_DOCUMENT", "")


def handler(event, _context):
    logger.info("Maintenance automation triggered: %s", json.dumps(event))
    event_arn = event.get("eventArn", "unknown")
    summary = event.get("summary", {})

    try:
        if SSM_DOCUMENT:
            result = _run_ssm_automation(event_arn)
        else:
            result = run_custom_actions(summary)
        status, detail = "SUCCESS", result
    except Exception as exc:  # noqa: BLE001 — we must always report outcome
        logger.exception("Automation failed")
        status, detail = "FAILED", str(exc)

    _report(event_arn, summary, status, detail)
    _update_record(event_arn, status, detail)
    return {"status": status}


def _run_ssm_automation(event_arn):
    resp = ssm.start_automation_execution(
        DocumentName=SSM_DOCUMENT,
        Parameters={"EventArn": [event_arn]},
    )
    execution_id = resp["AutomationExecutionId"]
    logger.info("Started SSM automation %s", execution_id)
    return f"SSM Automation started: {execution_id}"


def run_custom_actions(summary):
    """Run the team's bash maintenance script bundled with this Lambda.

    Contract with pre_maintenance.sh:
      arg $1        -> event ARN
      $SUMMARY_FILE -> path to JSON file containing the full summary
      $AFFECTED_IDS -> space-separated affected resource IDs
      stdout        -> shown as the Result on the Teams card / email
      exit code 0   -> SUCCESS, non-zero -> FAILED
    """
    task_root = os.environ.get("LAMBDA_TASK_ROOT", ".")
    script = os.path.join(task_root, "pre_maintenance.sh")

    env = os.environ.copy()
    # The awscli *module* is bundled via requirements.txt, but the `aws`
    # launcher script pip generates is platform-specific (a Windows build
    # produces one Lambda can't execute). Generate a Linux-safe launcher at
    # runtime instead, so bash scripts can call `aws ...` reliably.
    aws_bin_dir = "/tmp/awscli-bin"
    os.makedirs(aws_bin_dir, exist_ok=True)
    launcher = os.path.join(aws_bin_dir, "aws")
    with open(launcher, "w") as f:
        f.write("#!/usr/bin/env python3\n"
                "import sys\n"
                f"sys.path.insert(0, {task_root!r})\n"
                "from awscli.clidriver import main\n"
                "sys.exit(main())\n")
    os.chmod(launcher, 0o755)
    env["PATH"] = f"{aws_bin_dir}:{task_root}/bin:" + env.get("PATH", "")
    env["PYTHONPATH"] = task_root
    # Prefer raw entity IDs; the display field "impact" may contain Name tags
    ids = summary.get("entityIds") or [
        r.strip() for r in summary.get("impact", "").split(",")
        if r.strip() and not r.strip().startswith("No specific")]
    env["AFFECTED_IDS"] = " ".join(ids)

    with tempfile.NamedTemporaryFile("w", suffix=".json",
                                     delete=False) as f:
        json.dump(summary, f)
        env["SUMMARY_FILE"] = f.name

    result = subprocess.run(
        ["bash", script, summary.get("eventArn", "unknown")],
        capture_output=True, text=True, timeout=280, env=env)

    logger.info("Script stdout:\n%s", result.stdout)
    if result.stderr:
        logger.warning("Script stderr:\n%s", result.stderr)

    if result.returncode != 0:
        raise RuntimeError(
            f"pre_maintenance.sh exited {result.returncode}: "
            f"{(result.stderr or result.stdout)[-400:]}")

    return result.stdout.strip()[-500:] or "Script completed with no output."


def _report(event_arn, summary, status, detail):
    tr = summary.get("tracking", "")
    title = (f"[{tr}] " if tr else "") + \
        f"[AWS Health Automation {status}] {summary.get('service', 'AWS')}"
    body = (
        f"{title}\n\n"
        f"Maintenance event: {event_arn}\n"
        f"Window: {summary.get('when', 'n/a')}\n"
        f"Result: {detail}\n"
        f"Completed at: {datetime.now(timezone.utc).isoformat()}"
    )
    sns.publish(TopicArn=TOPIC_ARN, Subject=title[:100], Message=body)

    try:
        # Import the shared card builder from the notifier module
        from health_notifier import build_card, send_card_to_teams

        if status == "SUCCESS":
            style, emoji = "good", "\u2705"        # green title row
        else:
            style, emoji = "attention", "\U0001F534"  # red title row

        tracking = summary.get("tracking", "")
        card = build_card(
            title=title,
            subtitle=f"Automated maintenance action \u2022 {status}",
            tracking=tracking,
            style=style,
            emoji=emoji,
            rows=[
                ("Result", detail),
                ("Maintenance window", summary.get("when", "n/a")),
                ("Event", event_arn),
                ("Completed at", datetime.now(timezone.utc).isoformat()),
            ],
        )
        send_card_to_teams(card)
    except Exception:  # noqa: BLE001 — Teams failure must not mask SNS report
        logger.exception("Failed to post automation result to Teams")


def _update_record(event_arn, status, detail):
    TABLE.update_item(
        Key={"eventArn": event_arn},
        UpdateExpression="SET automationStatus = :s, automationDetail = :d",
        ExpressionAttributeValues={":s": status, ":d": detail},
    )
