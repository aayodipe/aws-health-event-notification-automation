# =============================================================================
# make-test-event.ps1  <instanceId-A> <instanceId-B> [minutesFromNow]
# Writes ..\test-event.json containing a scheduledChange Health event whose
# affected entities are your two real test instances, with startTime set
# minutesFromNow ahead (default 6) so the automation fires quickly.
# Each run gets a unique eventArn (dedup-safe).
# =============================================================================
param(
  [Parameter(Mandatory=$true)][string]$InstanceA,
  [Parameter(Mandatory=$true)][string]$InstanceB,
  [int]$MinutesFromNow = 6
)
$start = (Get-Date).ToUniversalTime().AddMinutes($MinutesFromNow).ToString("yyyy-MM-ddTHH:mm:00Z")
$end   = (Get-Date).ToUniversalTime().AddMinutes($MinutesFromNow + 60).ToString("yyyy-MM-ddTHH:mm:00Z")
$run   = Get-Date -Format "yyyyMMddHHmmss"

$detail = @{
  eventArn          = "arn:aws:health:us-east-1::event/EC2/TEST/scenario-$run"
  service           = "EC2"
  eventTypeCode     = "AWS_EC2_INSTANCE_REBOOT_MAINTENANCE_SCHEDULED"
  eventTypeCategory = "scheduledChange"
  eventRegion       = "us-east-1"
  statusCode        = "upcoming"
  startTime         = $start
  endTime           = $end
  eventDescription  = @(@{ latestDescription = "SCENARIO TEST: two instances with different maintenance scripts." })
  affectedEntities  = @(@{ entityValue = $InstanceA }, @{ entityValue = $InstanceB })
} | ConvertTo-Json -Depth 6 -Compress

# -InputObject preserves the single-element array (plain pipeline unwraps it
# on Windows PowerShell 5.1, producing invalid input for put-events)
$entry = ConvertTo-Json -Depth 8 -InputObject @(@{
  Source     = "custom.health.test"
  DetailType = "AWS Health Event"
  Detail     = $detail
})

Set-Content -Path "..\test-event.json" -Value $entry -Encoding ascii
if ((Get-Content "..\test-event.json" -TotalCount 1) -notmatch "^\[") {
  throw "test-event.json is not a JSON array - generation failed"
}
Write-Host "Wrote ..\test-event.json (validated: JSON array)"
Write-Host "  eventArn : .../scenario-$run"
Write-Host "  startTime: $start  (automation fires then)"
Write-Host ""
Write-Host "Fire it from the project root:"
Write-Host "  aws events put-events --entries file://test-event.json"
