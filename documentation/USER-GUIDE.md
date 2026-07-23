# AWS Health Automation — User Guide

How to **use** the system day to day: reading the alerts, responding to them, enrolling servers, and managing recipients. For architecture, deployment and troubleshooting, see the full documentation.

---

## 1. What you'll receive

Nothing to run — the system reacts to AWS on its own. When AWS publishes a Health event for our account you get, within seconds:

- **A card in the Teams channel**, colour-coded by severity
- **An email** with the same information

For scheduled maintenance, a **second card** reports the outcome of the automated procedures when the window arrives.

Expected volume: a few events per month.

## 2. Tracking numbers

Every card carries a bold **NN number** as a badge at the bottom right (NN001, NN002, …), and every email subject begins with it.

- The number identifies **one AWS event**, not one message.
- If AWS updates that event — the window moves, the description changes, or the issue is **resolved** — the follow-up card carries the **same number**, marked "🔁 UPDATE to earlier notification".
- The automation result card for a maintenance event carries the same number as its alert.
- Repeat notifications with nothing changed are suppressed, so a number only reappears when there is genuine news.

Practical use: search your mailbox for `NN014` and you get that incident's whole history — original alert, updates, resolution, automation result. Quote the number when raising a ticket or asking a colleague about an event.

## 3. Reading the card

| Band colour | Meaning | Your posture |
|---|---|---|
| 🔴 Red | Active issue affecting our resources | Act now — check workload health |
| 🟡 Yellow | Scheduled change / maintenance coming | Review before the window |
| 🔵 Blue | Account notification | Read; usually no action |
| 🟢 Green | Resolved, or automated action succeeded | Confirmation — nothing to do |
| 🔴 Red "Automation FAILED" | An automated procedure failed | Investigate — see §6 |

Fields:

- **Status** — Pending (not started), Ongoing, Resolved
- **Actionability** — "⚠️ Action Required" means our resources are involved; "Informational" means awareness only
- **Affected Resources** — the specific instances, shown by **Name tag** where available
- **Start / End time** — the window AWS has scheduled
- **Recommended Action** — our playbook guidance for this event type, when defined
- **Details** — AWS's own description (first paragraph)
- **Open AWS Health Dashboard** — full event detail in the console

## 4. How to respond

**🟡 Scheduled maintenance (most common)**
1. Check **Affected Resources** — is anything critical listed?
2. Check the **window** — does it clash with business hours or a release?
3. If the timing is bad, many EC2 maintenance events can be satisfied early by stopping and starting the instance yourself before the window (the Recommended Action row says when this applies).
4. If the affected servers are enrolled in automation (§5), expect the green result card at the window. If it never arrives, follow up.

**🔴 Active issue**
1. Check whether the affected resources are serving customers.
2. Open the Health Dashboard for AWS's live updates.
3. Follow the normal incident process — the card is early warning, not the whole story.
4. Watch for the follow-up card with the same NN number announcing resolution.

**🔵 Account notification** — read; forward if it concerns billing, security or deprecations in your area.

## 5. Enrolling a server so a script runs at its maintenance window

To have a script run at — or ahead of — a maintenance window, the affected server must be **enrolled**. Enrolment is done entirely with tags: no server is ever touched unless it carries them, and untagged servers appear on the result card as skipped.

### Step 1 — Opt the server in

Enrolment uses two tags. Add the first one to the affected server:

- **Key:** `MaintenanceAutomation`
- **Value:** `enabled`

This tag alone does nothing except make the server eligible. It is the safety switch.

### Step 2 — Choose how the script is delivered, and prepare it

Pick one of three options and prepare the script. Each option ends with the value you will use for the second tag.

**Option A — a bundled script (maintained by the platform team)**

- **What to modify:** two files.
  1. Add your script as a new file in `src/scripts/` — for example `snapshot-volumes.sh`.
  2. Register it in `src/pre_maintenance.sh`. Find the line `case "$SCRIPT" in`, then on the branch immediately below it, add your filename **without the `.sh` extension** to the list of names, separated by a pipe (`|`), before the closing `)`. For example, a branch reading `stop-instance)` becomes `stop-instance|snapshot-volumes)`.
- **What the script contains:** any valid bash — there is no required structure or boilerplate. What it must respect is the contract with the pipeline:
  - The instance ID is passed in as `$1`. Use it or ignore it as your procedure needs.
  - The script runs **inside the pipeline, not on the server**, so it acts on the instance remotely through AWS CLI calls. It cannot read or change the server's filesystem or restart services on it — use Option C for that.
  - Starting the script with `set -euo pipefail` is recommended, so that a failed command stops the script and is reported as a failure instead of being passed over silently.
  
  Typical contents are AWS CLI commands such as `aws ec2 create-snapshot`, `aws elbv2 deregister-targets`, or `aws ec2 stop-instances`, but these are examples only — the procedure is yours to define.
- **Output:** the result card shows only the **last ~500 characters** of everything the script prints. A script that prints thousands of lines will have all but its tail cut off, so print a few short summary lines rather than verbose progress. The complete output is always kept in CloudWatch Logs.
- **Success or failure:** every script finishes with an exit status — `0` means success, any other number means failure ("non-zero"). In bash this is the status of the last command that ran, or of the first failing command if the script starts with `set -e`. A zero status produces the green SUCCESS card; anything else produces the red FAILED card.
- **Also required:** any AWS permission the script uses must be added to the pipeline's IAM policy, then the pipeline redeployed.
- **Tag value:** the `<name>` you chose. It must match the filename without `.sh` and the name registered in the dispatcher, exactly. Use lowercase words separated by hyphens, no spaces or quotes — for example `snapshot-volumes`, `stop-instance`, `drain-and-snapshot`. The name is yours to choose; make it describe the procedure, not the server.

**Option B — an SSM Automation runbook (owned by your team)**

- **What to create:** Systems Manager → **Documents** → **Create document** → **Automation**. The console calls the result a *runbook*; its document type is Automation.
- **What the runbook contains:** the one requirement is that it accepts the server's ID from the pipeline. When a maintenance window fires, the pipeline starts your runbook with `InstanceId=<the affected instance>`, so the runbook must declare a parameter of exactly that name — SSM rejects the execution otherwise, and the result is a red FAILED card. In the document that means:

  ```yaml
  parameters:
    InstanceId:
      type: String
  mainSteps:
    ...
  ```

  The name is case-sensitive. Beyond that the steps are yours to define, using standard SSM actions — for example `aws:createSnapshot`, `aws:changeInstanceState`, or `aws:executeAwsApi` for any other API call. Steps run in order. If you have an existing runbook that names this parameter differently, it can be accommodated without rewriting it — ask the platform team.
- **Output:** the result card shows the execution ID, not the runbook's own output, because the runbook continues asynchronously after the pipeline hands off. Full step-by-step results are in Systems Manager → **Automation** → the execution.
- **Also required:** unless the runbook declares its own `assumeRole`, its steps run with the credentials of whatever started it — here, the **automation Lambda's execution role**, not the EC2 instance role. Any action the runbook performs must therefore be permitted in the pipeline's IAM policy. Giving the runbook its own role is the cleaner option when a team wants its permissions kept separate.
- **Tag value:** `ssm:<DocumentName>` — the `ssm:` prefix followed by the exact document name.
- **Benefit:** the runbook can be edited at any time in the console with no pipeline redeployment.

**Option C — a script that already lives on the server**

- **What to create:** an executable script on the instance itself, for example `/opt/scripts/pre-maintenance.sh`, placed there by your image, user-data, or configuration management.
- **What the script contains:** any valid shell script the operating system can run — there is no required structure. Unlike Option A it executes **on the server itself**, so it can do things only possible from inside: stopping services gracefully, flushing application state, writing to local logs. The same exit-status rule applies, so `set -euo pipefail` is recommended.
- **Output:** as with Option A, the result card shows only the **last ~500 characters**, so keep it to a few summary lines. The full output is retained in Systems Manager → **Run Command** → Command history, and the same exit-status rule decides SUCCESS or FAILED.
- **Also required:** the instance needs the SSM Agent **installed** — it is pre-installed on current Amazon Linux and Windows AMIs — and an instance profile including `AmazonSSMManagedInstanceCore`. Any AWS API call the script makes uses the **instance's** role, not the pipeline's.
- **Tag value:** `local:` followed by the full path, for example `local:/opt/scripts/pre-maintenance.sh`.

### Step 3 — Add the tags to the server

The server needs both tags. Add the second one alongside the first from Step 1:

| Key | Value |
|---|---|
| `MaintenanceAutomation` | `enabled` |
| `MaintenanceScript` | the value from your chosen option — `<name>`, `ssm:<DocumentName>`, or `local:<path>` |

Tags can be added in the console (EC2 → Instances → select the server → **Tags** → **Manage tags**) or with the AWS CLI. Type the values exactly and take care not to leave stray quotes or spaces — a trailing quote in the value will stop the server being matched.

### Step 4 — Confirm

Check both tags are present and exactly as intended:

```
aws ec2 describe-tags --filters "Name=resource-id,Values=i-XXXXXXXX" --output table
```

At the next maintenance window affecting that server, the result card will name the server, the option taken, and the outcome.

### Grouping and mixing

Servers that should behave identically simply share the same `MaintenanceScript` value — there is no group configuration to maintain. Servers affected by the same event may carry different values, including different options, and each runs its own procedure.

### To opt out

Remove the `MaintenanceAutomation` tag from the server. It will then be listed as skipped on any future result card and never acted upon.

> **Note — when automation runs.** Scripts currently run only for **scheduled maintenance** events, which announce a future window to act ahead of. **Issue** events (something already going wrong) and **informational** account notifications are notify-only: no script runs for them, whether or not the server is enrolled. Enrolment is therefore a one-time act that stays dormant until a maintenance event names that server. Automated responses to issues would be a separate capability, with its own tag and rules, rather than something these tags enable.

## 6. If an automation FAILED card appears

1. Read the **Result** row — it names the instance, the branch taken and the error.
2. Fuller output:
   - CloudWatch → Log groups → `/aws/lambda/<stack>-MaintenanceAutomationFunction-…`
   - SSM document runs: Systems Manager → **Automation** → the execution → the failed step
   - On-server runs: Systems Manager → **Run Command** → Command history → the invocation output
3. Perform the maintenance action manually if the window is imminent or has passed.
4. If the failure looks systemic (webhook, permissions), escalate to the system owner — see the runbook.

## 7. Email recipients

Add (prefer the team distribution list over individuals):

```
aws sns subscribe --topic-arn <TOPIC_ARN> --protocol email --notification-endpoint person@company.com
```

The recipient must then be confirmed **via CLI**, not by clicking the link in the email — mail scanners sometimes follow the unsubscribe link automatically and silently remove the subscription. Copy the `Token` from the confirmation email's link and run:

```
aws sns confirm-subscription --topic-arn <TOPIC_ARN> --token "<TOKEN>" --authenticate-on-unsubscribe true
```

Remove: `aws sns unsubscribe --subscription-arn <SUBSCRIPTION_ARN>` (requires AWS credentials — by design).

The topic ARN is in the stack outputs:

```
aws cloudformation describe-stacks --stack-name <stack> --query "Stacks[0].Outputs"
```

## 8. Sending a test alert (development only)

Production accepts real AWS events only. On the dev deployment:

```
cd setup
.\make-test-event.ps1 <instance-A> <instance-B> [minutesFromNow]
cd ..
aws events put-events --entries file://test-event.json
```

Each run generates a fresh event identity, so repeats are not suppressed. The result card appears after the procedures finish, so allow a minute or two beyond the window start.

## 9. Looking up past events

Every processed event is retained for 90 days in the DynamoDB table (name in the stack outputs), including its tracking number and, for maintenance events, the automation outcome:

```
aws dynamodb scan --table-name <TABLE> --query "Items[].{tracking:tracking.S, arn:eventArn.S, at:processedAt.S, automation:automationStatus.S}"
```

## 10. Changing where alerts go

1. Create a "Send webhook alerts to a channel" workflow on the new channel (Teams → channel ⋯ → Workflows), ideally under the service account.
2. Point the system at it — no redeployment:

```
aws ssm put-parameter --name /health-automation/teams-webhook --value "<NEW_WEBHOOK_URL>" --overwrite
```

3. Send a test (§8) to confirm.

## 11. Contacts

- **System owner:** [name/role]
- **Documentation:** the wiki page — architecture, deployment, runbook, troubleshooting
- **Failure alerts:** delivered automatically to the alert email; if you receive one, see the runbook or contact the owner.
