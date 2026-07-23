#!/usr/bin/env bash
# Scenario 1a — "web-standard" procedure: snapshot every EBS volume.
set -euo pipefail
ID="$1"
for VOL in $(aws ec2 describe-instances --instance-ids "$ID" \
    --query 'Reservations[].Instances[].BlockDeviceMappings[].Ebs.VolumeId' \
    --output text); do
  SNAP=$(aws ec2 create-snapshot --volume-id "$VOL" \
    --description "web-standard pre-maintenance ${ID}" \
    --tag-specifications 'ResourceType=snapshot,Tags=[{Key=CreatedBy,Value=health-automation-test}]' \
    --query SnapshotId --output text)
  echo "snapshot ${VOL} -> ${SNAP}"
done
