#!/usr/bin/env bash
# Scenario 1b — "db-special" procedure: (simulated) flush, then snapshot,
# then tag the instance to prove this distinct path ran.
set -euo pipefail
ID="$1"
echo "simulated DB flush for ${ID}"
for VOL in $(aws ec2 describe-instances --instance-ids "$ID" \
    --query 'Reservations[].Instances[].BlockDeviceMappings[].Ebs.VolumeId' \
    --output text); do
  SNAP=$(aws ec2 create-snapshot --volume-id "$VOL" \
    --description "db-special pre-maintenance ${ID}" \
    --tag-specifications 'ResourceType=snapshot,Tags=[{Key=CreatedBy,Value=health-automation-test}]' \
    --query SnapshotId --output text)
  echo "snapshot ${VOL} -> ${SNAP}"
done
aws ec2 create-tags --resources "$ID" \
  --tags "Key=LastDbSpecialRun,Value=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "db-special complete for ${ID}"
