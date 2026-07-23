# =============================================================================
# teardown.ps1 — removes everything create-test-resources.ps1 made:
# test instances, test snapshots, the SSM document, and the IAM role/profile.
# =============================================================================
$ErrorActionPreference = "Continue"

Write-Host "== Terminating test instances =="
$ids = aws ec2 describe-instances `
  --filters "Name=tag:Application,Values=scenario-test" "Name=instance-state-name,Values=pending,running,stopping,stopped" `
  --query "Reservations[].Instances[].InstanceId" --output text
if ($ids) {
  aws ec2 terminate-instances --instance-ids $ids.Split() | Out-Null
  Write-Host "terminating: $ids"
  aws ec2 wait instance-terminated --instance-ids $ids.Split()
} else { Write-Host "none found" }

Write-Host "== Deleting test snapshots =="
$snaps = aws ec2 describe-snapshots --owner-ids self `
  --filters "Name=tag:CreatedBy,Values=health-automation-test" `
  --query "Snapshots[].SnapshotId" --output text
if ($snaps) {
  foreach ($s in $snaps.Split()) { aws ec2 delete-snapshot --snapshot-id $s; Write-Host "deleted $s" }
} else { Write-Host "none found" }

Write-Host "== Deleting SSM document =="
aws ssm delete-document --name HealthAutomationTestDoc 2>$null
Write-Host "== Deleting IAM instance profile + role =="
$roleName = "health-automation-test-instance-role"
aws iam remove-role-from-instance-profile --instance-profile-name $roleName --role-name $roleName 2>$null
aws iam delete-instance-profile --instance-profile-name $roleName 2>$null
aws iam detach-role-policy --role-name $roleName --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore 2>$null
aws iam delete-role --role-name $roleName 2>$null

Write-Host ""
Write-Host "Teardown complete. (Health-automation stack itself is untouched.)"
