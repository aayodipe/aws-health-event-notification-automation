# Scenario Test Kit — Three Maintenance-Script Patterns

Tests, in your real AWS account and Teams channel, the three ways per-server
maintenance scripts can run when AWS marks multiple servers for maintenance:

| Scenario | MaintenanceScript tag value | What runs |
|---|---|---|
| 1 | `web-standard` or `db-special` | A bundled bash script inside the Lambda |
| 2 | `ssm:HealthAutomationTestDoc` | An SSM Automation document |
| 3 | `local:/opt/scripts/pre-maintenance.sh` | A script already ON the server (SSM Run Command) |

One dispatcher (`src/pre_maintenance.sh`) reads each affected instance's tag
and routes it. Two instances with different tags in one event = two different
automations from a single maintenance notification — exactly your question.

**Cost while testing:** two t3.micro instances ≈ $0.02/hour + a few tiny
snapshots (deleted by teardown). Everything is removed by `teardown.ps1`.

---

## Step 0 — Deploy the dispatcher code (once)

From this kit, copy into your existing project, overwriting:

- `template.yaml`  → project root (adds EC2/SSM permissions to the automation Lambda)
- `src\*` (all of it: `pre_maintenance.sh`, `scripts\`, `maintenance_automation.py`,
  `health_notifier.py`, `requirements.txt`) → project `src\`

Then:

```powershell
sam build     # first build is slower: it bundles the AWS CLI for bash
sam deploy
```

## Step 1 — Create the test resources

```powershell
cd setup
.\create-test-resources.ps1
```

Creates: the SSM document, an instance role with SSM access, and two instances:

- `test-web-a` — tagged `MaintenanceScript=web-standard`
- `test-db-b`  — tagged `MaintenanceScript=db-special`

Note the two instance IDs it prints.

## Step 2 — Run 1: Scenario 1 (two different bundled scripts)

```powershell
.\make-test-event.ps1 <id-A> <id-B>          # writes ..\test-event.json, start = now+6 min
cd ..
aws events put-events --entries file://test-event.json
```

Expected:

1. Immediately: the yellow maintenance card + email, listing **both instances
   by Name tag** (`test-web-a, test-db-b`)
2. ~6 minutes later: the green result card. Its Result text shows the split:
   `[test-web-a] scenario 1 -> bundled web-standard.sh ... [test-db-b] ... db-special.sh`
3. Proof: `aws ec2 describe-snapshots --owner-ids self --filters "Name=tag:CreatedBy,Values=health-automation-test"`
   shows snapshots from both scripts; `test-db-b` also gained a
   `LastDbSpecialRun` tag (only the db-special path sets it).

## Step 3 — Run 2: Scenario 2 (one server switches to an SSM document)

Retag server B to use the document path:

```powershell
aws ec2 create-tags --resources <id-B> --tags "Key=MaintenanceScript,Value=ssm:HealthAutomationTestDoc"
cd setup
.\make-test-event.ps1 <id-A> <id-B>
cd ..
aws events put-events --entries file://test-event.json
```

Expected in the result card: A runs `web-standard` as before; B shows
`scenario 2 -> SSM Automation document` with an execution ID. Verify:

```powershell
aws ssm describe-automation-executions --filters "Key=DocumentNamePrefix,Values=HealthAutomationTestDoc" --query "AutomationExecutionMetadataList[0].{Status:AutomationExecutionStatus}"
aws ec2 describe-tags --filters "Name=resource-id,Values=<id-B>" "Name=key,Values=LastSsmDocRun"
```

## Step 4 — Run 3: Scenario 3 (script on the server itself)

> Wait until ~5 minutes after instance launch so the SSM agent is registered.
> Check with: `aws ssm describe-instance-information --query "InstanceInformationList[].InstanceId"` —
> both IDs should be listed.

```powershell
aws ec2 create-tags --resources <id-B> --tags "Key=MaintenanceScript,Value=local:/opt/scripts/pre-maintenance.sh"
cd setup
.\make-test-event.ps1 <id-A> <id-B>
cd ..
aws events put-events --entries file://test-event.json
```

Expected in the result card: B shows `scenario 3 -> on-server script` and the
script's own output line ("on-server maintenance script ran on <hostname>...").
The script was installed on the instance at launch by user-data — it only
exists on the server, proving the on-box path.

## Step 5 — Bonus checks (optional)

- **Skip behavior:** remove the tag from B
  (`aws ec2 delete-tags --resources <id-B> --tags Key=MaintenanceScript`), fire
  another event: the card shows `SKIP test-db-b: no MaintenanceScript tag` while
  A still runs.
- **Failure surface:** tag B with a nonsense value
  (`Value=does-not-exist`): the run posts a **red FAILED** card with
  `WARN ... unknown MaintenanceScript value`.

## Step 6 — Teardown

```powershell
cd setup
.\teardown.ps1
```

Terminates the instances, deletes test snapshots, the SSM document, and the
instance role. The health-automation stack itself is untouched. If you also
want to revert the Lambda to the placeholder behavior, redeploy your previous
`src\maintenance_automation.py` — or simply leave the dispatcher in place;
with no tagged production instances it does nothing.

---

## Reading the design

- `MaintenanceAutomation=enabled` — opt-in guard; untouched instances are never acted on
- `MaintenanceScript=<value>` — picks the automation per instance:
  bundled name / `ssm:<Doc>` / `local:<path>`
- Same-tag groups of servers share behavior automatically; mixed tags in one
  event give per-server behavior — no central mapping to maintain.
