# =============================================================================
# create-test-resources.ps1
# Creates everything needed to test the three maintenance-script scenarios:
#   - IAM role + instance profile with SSM access (for Scenario 3)
#   - SSM Automation document "HealthAutomationTestDoc" (Scenario 2)
#   - Two t3.micro test instances with scenario tags:
#       test-web-a : MaintenanceScript=web-standard        (Scenario 1)
#       test-db-b  : MaintenanceScript=db-special          (Scenario 1, run 1)
#     (You will retag test-db-b for Scenarios 2 and 3 between runs.)
# Cost: ~$0.02/hour while running. Run teardown.ps1 when finished.
# =============================================================================
$ErrorActionPreference = "Stop"

Write-Host "== 1/5 IAM role + instance profile for SSM =="
$roleName = "health-automation-test-instance-role"
$trust = '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"ec2.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
try {
  aws iam get-role --role-name $roleName 2>$null | Out-Null
  Write-Host "role exists"
} catch {
  aws iam create-role --role-name $roleName --assume-role-policy-document $trust | Out-Null
}
aws iam attach-role-policy --role-name $roleName --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
try { aws iam create-instance-profile --instance-profile-name $roleName 2>$null | Out-Null } catch {}
try { aws iam add-role-to-instance-profile --instance-profile-name $roleName --role-name $roleName 2>$null } catch {}
Write-Host "waiting 15s for IAM propagation..." ; Start-Sleep -Seconds 15

Write-Host "== 2/5 SSM Automation document (Scenario 2) =="
$docName = "HealthAutomationTestDoc"
$exists = aws ssm list-documents --filters "Key=Name,Values=$docName" --query "DocumentIdentifiers[0].Name" --output text
if ($exists -eq $docName) {
  aws ssm update-document --name $docName --content file://maintenance-doc.yaml --document-format YAML --document-version '$LATEST' 2>$null
  Write-Host "document updated (or unchanged)"
} else {
  aws ssm create-document --name $docName --document-type Automation --document-format YAML --content file://maintenance-doc.yaml | Out-Null
  Write-Host "document created"
}

Write-Host "== 3/5 Latest Amazon Linux 2023 AMI =="
$ami = aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 --query Parameter.Value --output text
Write-Host "AMI: $ami"

Write-Host "== 4/5 Launch two test instances =="
# user-data installs the on-server script used by Scenario 3
$userData = @'
#!/bin/bash
mkdir -p /opt/scripts
cat > /opt/scripts/pre-maintenance.sh << "EOS"
#!/bin/bash
echo "on-server maintenance script ran on $(hostname) at $(date -u)"
echo "$(date -u) maintenance ran" >> /var/tmp/maintenance-history.log
EOS
chmod +x /opt/scripts/pre-maintenance.sh
'@

function New-TestInstance($name, $script) {
  $tags = "ResourceType=instance,Tags=[{Key=Name,Value=$name},{Key=MaintenanceAutomation,Value=enabled},{Key=MaintenanceScript,Value=$script},{Key=Application,Value=scenario-test}]"
  $id = aws ec2 run-instances `
    --image-id $ami --instance-type t3.micro --count 1 `
    --iam-instance-profile "Name=$roleName" `
    --user-data $userData `
    --tag-specifications $tags `
    --query "Instances[0].InstanceId" --output text
  Write-Host "$name -> $id  (MaintenanceScript=$script)"
  return $id
}

$idA = New-TestInstance "test-web-a" "web-standard"
$idB = New-TestInstance "test-db-b"  "db-special"

Write-Host "== 5/5 Waiting for instances to be running =="
aws ec2 wait instance-running --instance-ids $idA $idB
Write-Host ""
Write-Host "READY."
Write-Host "  test-web-a: $idA"
Write-Host "  test-db-b : $idB"
Write-Host ""
Write-Host "Next: .\make-test-event.ps1 $idA $idB   (then aws events put-events)"
Write-Host "NOTE: Scenario 3 needs the SSM agent registered; allow ~3-4 minutes"
Write-Host "after launch before running that scenario."
