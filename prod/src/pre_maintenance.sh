#!/usr/bin/env bash
# =============================================================================
# pre_maintenance.sh — DISPATCHER
# Runs at the maintenance window for every affected instance and routes each
# one to its own automation based on the MaintenanceScript tag:
#
#   Tag value            What runs                              Option
#   -------------------  -------------------------------------  ------
#   <name>               bundled scripts/<name>.sh              A
#   ssm:<DocumentName>   SSM Automation runbook                 B
#   local:<path>         script ON the server via Run Command   C
#   (no tag)             skipped
#
# Bundled names must be registered in the allow-list in the case block below.
#
# Guard: only instances tagged MaintenanceAutomation=enabled are acted on.
# stdout becomes the Result text on the Teams card; exit != 0 => FAILED card.
# =============================================================================
set -uo pipefail

EVENT_ARN="${1:-unknown}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
echo "Dispatcher started for ${EVENT_ARN}"

# Fail loudly if the AWS CLI is unusable - otherwise every tag lookup fails
# silently and instances get skipped with a misleading "not opted in".
if ! aws --version >/dev/null 2>&1; then
  echo "FATAL: aws CLI not executable inside the Lambda package"
  exit 1
fi

FAILURES=0

get_tag () {  # get_tag <instance-id> <key>
  # Sanitize: drop stray quotes/CR that shell quoting mishaps can bake into
  # tag values, then trim whitespace in pure bash (no xargs/awk - the Lambda
  # runtime image is minimal and may not ship them).
  local v
  v=$(aws ec2 describe-tags \
    --filters "Name=resource-id,Values=$1" "Name=key,Values=$2" \
    --query 'Tags[0].Value' --output text 2>/dev/null | tr -d '"\r')
  v="${v#"${v%%[![:space:]]*}"}"
  v="${v%"${v##*[![:space:]]}"}"
  printf '%s' "$v"
}

for ID in ${AFFECTED_IDS:-}; do
  [[ "$ID" == i-* ]] || { echo "SKIP ${ID}: not an EC2 instance"; continue; }

  ENABLED=$(get_tag "$ID" MaintenanceAutomation)
  if [[ "$ENABLED" != "enabled" ]]; then
    echo "SKIP ${ID}: not opted in (MaintenanceAutomation tag)"
    continue
  fi

  SCRIPT=$(get_tag "$ID" MaintenanceScript)
  NAME=$(get_tag "$ID" Name); [[ "$NAME" == "None" ]] && NAME="$ID"

  case "$SCRIPT" in

    # --- Bundled scripts (Option A) ---------------------------------
    # Register each approved procedure below: add its filename WITHOUT the
    # .sh extension, separated by a pipe, before the closing bracket. The
    # matching file must exist in scripts/. This list is an allow-list, so a
    # mistyped tag value can never execute an unintended script.
    #   example:  snapshot-volumes|drain-and-snapshot)
    no-bundled-procedure-registered)
      echo "[$NAME] scenario 1 -> bundled ${SCRIPT}.sh"
      if bash "${HERE}/scripts/${SCRIPT}.sh" "$ID"; then
        echo "[$NAME] ${SCRIPT}: OK"
      else
        echo "[$NAME] ${SCRIPT}: FAILED"; FAILURES=$((FAILURES+1))
      fi
      ;;

    ssm:*)                                         # --- Scenario 2: SSM doc ---
      DOC="${SCRIPT#ssm:}"
      echo "[$NAME] scenario 2 -> SSM Automation document ${DOC}"
      EXEC_ID=$(aws ssm start-automation-execution \
        --document-name "$DOC" \
        --parameters "InstanceId=${ID}" \
        --query AutomationExecutionId --output text) \
        && echo "[$NAME] started SSM execution ${EXEC_ID}" \
        || { echo "[$NAME] SSM start FAILED"; FAILURES=$((FAILURES+1)); }
      ;;

    local:*)                                       # --- Scenario 3: on-server ---
      SCRIPT_PATH="${SCRIPT#local:}"
      echo "[$NAME] scenario 3 -> on-server script ${SCRIPT_PATH}"
      # JSON form: the CLI shorthand parser rejects quoted list syntax
      PARAMS="{\"commands\":[\"${SCRIPT_PATH}\"]}"
      CMD_ID=$(aws ssm send-command \
        --instance-ids "$ID" \
        --document-name AWS-RunShellScript \
        --parameters "$PARAMS" \
        --query Command.CommandId --output text) || CMD_ID=""
      if [[ -z "$CMD_ID" ]]; then
        echo "[$NAME] send-command FAILED (SSM agent/role?)"
        FAILURES=$((FAILURES+1)); continue
      fi
      # Wait briefly for the command to finish and fetch its output
      for _ in $(seq 1 12); do
        STATUS=$(aws ssm get-command-invocation --command-id "$CMD_ID" \
          --instance-id "$ID" --query Status --output text 2>/dev/null || echo Pending)
        [[ "$STATUS" =~ ^(Success|Failed|Cancelled|TimedOut)$ ]] && break
        sleep 5
      done
      OUT=$(aws ssm get-command-invocation --command-id "$CMD_ID" \
        --instance-id "$ID" --query StandardOutputContent --output text 2>/dev/null)
      echo "[$NAME] on-server script ${STATUS}: ${OUT:0:120}"
      [[ "$STATUS" == "Success" ]] || FAILURES=$((FAILURES+1))
      ;;

    None|"")
      echo "SKIP ${NAME}: no MaintenanceScript tag"
      ;;

    *)
      echo "WARN ${NAME}: unknown MaintenanceScript value '${SCRIPT}'"
      FAILURES=$((FAILURES+1))
      ;;
  esac
done

echo "Dispatcher done. Failures: ${FAILURES}"
exit $(( FAILURES > 0 ? 1 : 0 ))
