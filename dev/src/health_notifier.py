"""
AWS Health event notifier (card v2).

Triggered by EventBridge for every aws.health event. Responsibilities:
  1. De-duplicate events (DynamoDB, keyed on eventArn).
  2. Build a rich card: title, status, category, region/AZ, start+end times,
     affected resources (EC2 Name tags when resolvable), service,
     actionability, account name-number, and detail paragraph.
  3. Publish to SNS (email) and post an Adaptive Card to Teams.
  4. For scheduled maintenance events with a start time, create a one-time
     EventBridge Scheduler entry that invokes the automation Lambda at the
     start of the maintenance window.
"""

import json
import logging
import os
import time
import urllib.request
from datetime import datetime, timezone

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

sns = boto3.client("sns")
ssm = boto3.client("ssm")
ec2 = boto3.client("ec2")
iam = boto3.client("iam")
ddb = boto3.resource("dynamodb")
scheduler = boto3.client("scheduler")

TABLE = ddb.Table(os.environ["EVENTS_TABLE"])
TOPIC_ARN = os.environ["SNS_TOPIC_ARN"]
WEBHOOK_PARAM = os.environ["TEAMS_WEBHOOK_PARAM"]
# .get(): these two exist only on the notifier function; the automation
# Lambda imports this module for build_card and must not crash without them.
SCHEDULER_ROLE_ARN = os.environ.get("SCHEDULER_ROLE_ARN", "")
AUTOMATION_FUNCTION_ARN = os.environ.get("AUTOMATION_FUNCTION_ARN", "")

_ACCOUNT_ALIAS_CACHE = {}

# Header band style + emoji per event category.
#   attention = red, warning = yellow, good = green, accent = blue
HEADER_STYLES = {
    "issue": ("attention", "\U0001F534"),               # red    - high impact
    "scheduledChange": ("warning", "\U0001F7E1"),       # yellow - warning
    "accountNotification": ("accent", "\U0001F535"),    # blue   - info
}

CATEGORY_LABELS = {
    "issue": "Issue",
    "scheduledChange": "Scheduled Change",
    "accountNotification": "Account Notification",
    "investigation": "Investigation",
}

STATUS_LABELS = {
    "open": "Ongoing",
    "upcoming": "Pending",
    "closed": "Resolved",
}


def handler(event, _context):
    logger.info("Received event: %s", json.dumps(event))
    detail = event.get("detail", {})
    event_arn = detail.get("eventArn", event.get("id", "unknown"))

    fingerprint = _fingerprint(detail)
    existing = _get_record(event_arn)

    if existing and existing.get("fingerprint") == fingerprint:
        logger.info("Unchanged duplicate %s, skipping", event_arn)
        return {"status": "duplicate"}

    if existing:
        tracking = existing.get("tracking") or _next_tracking_number()
        update_type = "UPDATE"
    else:
        tracking = _next_tracking_number()
        update_type = "NEW"

    summary = _summarize(event, detail)
    summary["tracking"] = tracking
    summary["updateType"] = update_type

    _publish_email(summary)
    _post_to_teams(summary)

    if update_type == "NEW" and _is_scheduled_maintenance(detail):
        _schedule_automation(event_arn, detail, summary)

    _record(event_arn, summary, fingerprint)
    return {"status": "notified", "eventArn": event_arn,
            "tracking": tracking, "updateType": update_type}


# ---------- Formatting ----------

def _pretty_title(type_code, service):
    """AWS_EC2_INSTANCE_REBOOT_MAINTENANCE_SCHEDULED
       -> 'EC2 Instance Reboot Maintenance Scheduled'."""
    words = type_code.replace("AWS_", "", 1).split("_")
    pretty = []
    for w in words:
        # keep service acronyms uppercase (EC2, RDS, S3, ...)
        pretty.append(w if w.upper() == service.upper() or len(w) <= 3
                      else w.capitalize())
    return " ".join(pretty)


def _status_label(detail):
    code = (detail.get("statusCode") or "").lower()
    if code in STATUS_LABELS:
        return STATUS_LABELS[code]
    # Derive from times when statusCode is missing
    now = datetime.now(timezone.utc)
    start = _parse_time(detail.get("startTime"))
    end = _parse_time(detail.get("endTime"))
    if end and end < now:
        return "Resolved"
    if start and start > now:
        return "Pending"
    if start:
        return "Ongoing"
    return "Active"


def _actionability(detail):
    category = detail.get("eventTypeCategory", "")
    has_resources = bool(detail.get("affectedEntities"))
    if category == "scheduledChange":
        return "\u26A0\uFE0F Action Required"
    if category == "issue":
        return "Action Required" if has_resources else "Monitor"
    return "Informational \u2014 no action required"


def _recommended_action(detail):
    """A concrete next step, when one can be determined for the event type."""
    category = detail.get("eventTypeCategory", "")
    code = detail.get("eventTypeCode", "")
    specific = {
        "AWS_EC2_INSTANCE_REBOOT_MAINTENANCE_SCHEDULED":
            "No action needed to allow the reboot; to control timing, stop/start "
            "the instance yourself before the window.",
        "AWS_EC2_INSTANCE_RETIREMENT_SCHEDULED":
            "Stop and start the instance before the retirement date to migrate "
            "it to healthy hardware (note: instance-store data will be lost).",
        "AWS_RDS_PLANNED_LIFECYCLE_EVENT":
            "Review the RDS maintenance window and apply the update during "
            "off-peak hours if possible.",
    }
    if code in specific:
        return specific[code]
    generic = {
        "issue": "Check workload health in the affected region and fail over "
                 "if customer impact is observed.",
        "scheduledChange": "Verify the affected resources and confirm the "
                           "automated pre/post maintenance scripts are armed.",
        "accountNotification": "",
    }
    return generic.get(category, "")


def _region_with_az(detail, event):
    region = detail.get("eventRegion", event.get("region", "global"))
    az = detail.get("availabilityZone")
    if not az and isinstance(detail.get("eventMetadata"), dict):
        az = detail["eventMetadata"].get("availabilityZone")
    return f"{region} ({az})" if az else region


def _first_paragraph(detail):
    descriptions = detail.get("eventDescription", [])
    text = descriptions[0].get("latestDescription", "") if descriptions else ""
    for sep in ("\\n\\n", "\n\n"):
        if sep in text:
            text = text.split(sep)[0]
            break
    return text.strip()


def _resolve_entity_names(entities):
    """Return display names for affected resources.
    EC2 instance IDs are resolved to their Name tag when possible."""
    values = [e.get("entityValue", "") for e in entities if e.get("entityValue")]
    if not values:
        return "No specific resources listed"

    instance_ids = [v for v in values if v.startswith("i-")]
    names = {}
    if instance_ids:
        try:
            resp = ec2.describe_instances(InstanceIds=instance_ids)
            for res in resp.get("Reservations", []):
                for inst in res.get("Instances", []):
                    tag = next((t["Value"] for t in inst.get("Tags", [])
                                if t["Key"] == "Name"), None)
                    if tag:
                        names[inst["InstanceId"]] = tag
        except Exception:  # noqa: BLE001 - test/retired IDs won't resolve
            logger.warning("Could not resolve EC2 Name tags", exc_info=True)

    display = [names.get(v, v) for v in values]
    return ", ".join(display)


def _account_label(event):
    """'account-alias-123456789012' (falls back to the bare account ID)."""
    account_id = event.get("account", "")
    if account_id in _ACCOUNT_ALIAS_CACHE:
        alias = _ACCOUNT_ALIAS_CACHE[account_id]
    else:
        alias = ""
        try:
            aliases = iam.list_account_aliases().get("AccountAliases", [])
            alias = aliases[0] if aliases else ""
        except Exception:  # noqa: BLE001
            logger.warning("Could not fetch account alias", exc_info=True)
        _ACCOUNT_ALIAS_CACHE[account_id] = alias
    return f"{alias}-{account_id}" if alias else account_id


def _parse_time(value):
    if not value:
        return None
    try:
        return datetime.strptime(
            value, "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=timezone.utc)
    except ValueError:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None


def _summarize(event, detail):
    type_code = detail.get("eventTypeCode", "UNKNOWN_EVENT")
    category = detail.get("eventTypeCategory", "accountNotification")
    service = detail.get("service", "AWS")
    start = detail.get("startTime", "Not specified")
    end = detail.get("endTime", "Not specified")

    return {
        "eventArn": detail.get("eventArn", ""),
        "title": _pretty_title(type_code, service),
        "status": _status_label(detail),
        "category": category,
        "categoryLabel": CATEGORY_LABELS.get(category, category),
        "service": service,
        "region": _region_with_az(detail, event),
        "startTime": start,
        "endTime": end,
        "when": f"Start: {start} | End: {end}",
        "impact": _resolve_entity_names(detail.get("affectedEntities", [])),
        "entityIds": [e.get("entityValue", "")
                      for e in detail.get("affectedEntities", [])
                      if e.get("entityValue")],
        "actionability": _actionability(detail),
        "account": _account_label(event),
        "recommendedAction": _recommended_action(detail),
        "details": _first_paragraph(detail) or type_code,
    }


# ---------- Card building ----------

def build_card(title, rows, style="accent", emoji="", subtitle="",
               tracking=""):
    """Single-column 'table': colored title row on top, one row per item.
    A row of ("__columns__", [(label, value), (label, value)]) renders as
    one row split into side-by-side cells. `tracking` renders as a bold,
    non-clickable button-style badge at the bottom right."""
    header_items = [{
        "type": "TextBlock", "size": "Large", "weight": "Bolder",
        "text": f"{emoji} {title}".strip(), "wrap": True,
    }]
    if subtitle:
        header_items.append({
            "type": "TextBlock", "text": subtitle,
            "isSubtle": True, "spacing": "None", "wrap": True,
        })

    body = [{
        "type": "Container",
        "style": style,          # <- severity color of the title row
        "bleed": True,
        "items": header_items,
    }]

    for label, value in rows:
        if label == "__columns__":
            columns = []
            for cell_label, cell_value in value:
                columns.append({
                    "type": "Column", "width": "stretch",
                    "items": [
                        {"type": "TextBlock", "weight": "Bolder",
                         "size": "Small", "isSubtle": True,
                         "text": cell_label.upper()},
                        {"type": "TextBlock", "text": str(cell_value)[:500],
                         "wrap": True, "spacing": "None"},
                    ],
                })
            body.append({
                "type": "Container", "separator": True, "spacing": "Small",
                "items": [{"type": "ColumnSet", "columns": columns}],
            })
            continue
        body.append({
            "type": "Container",
            "separator": True,
            "spacing": "Small",
            "items": [
                {"type": "TextBlock", "weight": "Bolder", "size": "Small",
                 "isSubtle": True, "text": label.upper()},
                {"type": "TextBlock", "text": str(value)[:500],
                 "wrap": True, "spacing": "None"},
            ],
        })

    # Bottom row: dashboard button on the left, tracking "button" bottom-right.
    # Both are ActionSets so they render at identical button size; the tracking
    # one is an Action.Submit that Workflows webhooks never wire up, so clicking
    # it does nothing (visually a button, effectively inert).
    footer_columns = [{
        "type": "Column", "width": "stretch",
        "items": [{
            "type": "ActionSet",
            "actions": [{
                "type": "Action.OpenUrl",
                "title": "Open AWS Health Dashboard",
                "url": "https://health.aws.amazon.com/health/home#/account/dashboard/",
            }],
        }],
    }]
    if tracking:
        footer_columns.append({
            "type": "Column", "width": "auto",
            "verticalContentAlignment": "Center",
            "items": [{
                "type": "ActionSet",
                "actions": [{
                    "type": "Action.Submit",
                    "title": tracking,
                }],
            }],
        })
    body.append({
        "type": "ColumnSet",
        "spacing": "Medium",
        "separator": True,
        "columns": footer_columns,
    })

    return {
        "type": "message",
        "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {
                "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                "type": "AdaptiveCard",
                "version": "1.4",
                "body": body,
            },
        }],
    }


def send_card_to_teams(card):
    webhook = ssm.get_parameter(Name=WEBHOOK_PARAM)["Parameter"]["Value"]
    req = urllib.request.Request(
        webhook, data=json.dumps(card).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        logger.info("Teams webhook responded %s", resp.status)


# ---------- Delivery ----------

def _post_to_teams(s):
    style, emoji = HEADER_STYLES.get(s["category"], ("accent", ""))
    if s.get("status") == "Resolved":
        style, emoji = "good", "\u2705"  # resolved updates go green
    rows = [
        ("__columns__", [("Status", s["status"]),
                         ("Actionability", s["actionability"])]),
        ("__columns__", [("Event Category", s["categoryLabel"]),
                         ("Service", s["service"])]),
        ("__columns__", [("Account", s["account"]),
                         ("Region", s["region"])]),
        ("__columns__", [("Start time", s["startTime"]),
                         ("End time", s["endTime"])]),
        ("Affected Resources", s["impact"]),
    ]
    if s.get("recommendedAction"):
        rows.append(("Recommended Action", s["recommendedAction"]))
    rows.append(("Details", s["details"]))
    card = build_card(
        title=s["title"],
        subtitle=(f"{s['service']} \u2022 {s['region']} \u2022 {s['status']}"
                  + (" \u2022 \U0001F501 UPDATE to earlier notification"
                     if s.get("updateType") == "UPDATE" else "")),
        style=style,
        emoji=emoji,
        rows=rows,
        tracking=s.get("tracking", ""),
    )
    send_card_to_teams(card)


def _publish_email(s):
    body = (
        f"[AWS Health] {s['title']}\n\n"
        f"STATUS:       {s['status']}\n"
        f"CATEGORY:     {s['categoryLabel']}\n"
        f"SERVICE:      {s['service']}\n"
        f"REGION:       {s['region']}\n"
        f"START:        {s['startTime']}\n"
        f"END:          {s['endTime']}\n"
        f"RESOURCES:    {s['impact']}\n"
        f"ACTIONABILITY:{s['actionability']}\n"
        + (f"RECOMMENDED:  {s['recommendedAction']}\n" if s.get("recommendedAction") else "")
        + f"ACCOUNT:      {s['account']}\n\n"
        f"DETAILS:\n{s['details']}\n\n"
        f"Event ARN: {s['eventArn']}"
    )
    prefix = f"[{s.get('tracking', '')}]" if s.get("tracking") else ""
    update_note = " (UPDATE)" if s.get("updateType") == "UPDATE" else ""
    sns.publish(TopicArn=TOPIC_ARN,
                Subject=f"{prefix}{update_note} [AWS Health] {s['title']}"[:100],
                Message=f"Tracking: {s.get('tracking', 'n/a')}{update_note}\n\n" + body)


# ---------- Maintenance automation scheduling ----------

def _is_scheduled_maintenance(detail):
    return (detail.get("eventTypeCategory") == "scheduledChange"
            and detail.get("startTime"))


def _schedule_automation(event_arn, detail, summary):
    start = _parse_time(detail["startTime"])
    if not start:
        logger.warning("Unparseable startTime %s; skipping scheduling",
                       detail["startTime"])
        return

    if start <= datetime.now(timezone.utc):
        logger.info("Maintenance already started; invoking automation is left "
                    "to on-demand handling.")
        return

    name = "health-maint-" + event_arn.split("/")[-1][:40]
    scheduler.create_schedule(
        Name=name,
        ScheduleExpression=f"at({start.strftime('%Y-%m-%dT%H:%M:%S')})",
        FlexibleTimeWindow={"Mode": "OFF"},
        ActionAfterCompletion="DELETE",
        Target={
            "Arn": AUTOMATION_FUNCTION_ARN,
            "RoleArn": SCHEDULER_ROLE_ARN,
            "Input": json.dumps({"eventArn": event_arn, "summary": summary}),
        },
    )
    logger.info("Scheduled automation %s for %s", name, start.isoformat())


# ---------- Persistence ----------

def _get_record(event_arn):
    return TABLE.get_item(Key={"eventArn": event_arn}).get("Item")


def _fingerprint(detail):
    """Change signature: if any of these move, it's a new update worth sending."""
    descriptions = detail.get("eventDescription", [])
    desc = descriptions[0].get("latestDescription", "") if descriptions else ""
    return json.dumps({
        "status": detail.get("statusCode", ""),
        "start": detail.get("startTime", ""),
        "end": detail.get("endTime", ""),
        "desc": desc[:300],
        "entities": sorted(e.get("entityValue", "")
                           for e in detail.get("affectedEntities", [])),
    }, sort_keys=True)


def _next_tracking_number():
    """Atomically allocate the next NN-number via a DynamoDB counter item."""
    resp = TABLE.update_item(
        Key={"eventArn": "TRACKING#COUNTER"},
        UpdateExpression="ADD seq :one",
        ExpressionAttributeValues={":one": 1},
        ReturnValues="UPDATED_NEW",
    )
    return f"NN{int(resp['Attributes']['seq']):03d}"


def _record(event_arn, summary, fingerprint):
    TABLE.put_item(Item={
        "eventArn": event_arn,
        "tracking": summary.get("tracking", ""),
        "fingerprint": fingerprint,
        "summary": json.dumps(summary),
        "processedAt": datetime.now(timezone.utc).isoformat(),
        "ttl": int(time.time()) + 90 * 24 * 3600,  # keep 90 days
    })
