# Source from Bash in examples/cloud-run. Loading this file makes no cloud calls.
PROJECT=manglaria-staging
REGION=us-central1
JOB=insitubiomass-m002-canary
ACCOUNT="insitubiomass-m002@$PROJECT.iam.gserviceaccount.com"
API=https://run.googleapis.com/v2
PARENT="projects/$PROJECT/locations/$REGION"
RESOURCE="$PARENT/jobs/$JOB"

api() {
  local token
  token=$(gcloud auth print-access-token) || return 1
  curl --silent --show-error --fail --max-time 40 \
    --header @<(printf 'Authorization: Bearer %s\n' "$token") \
    --header 'Content-Type: application/json' "$@"
}
wait_op() {
  local name=$1 state i
  for ((i=0; i<120; i++)); do
    state=$(api "$API/$name") || return 1
    if jq -e '.done == true' <<<"$state" >/dev/null; then
      jq -e 'if .error then error(.error.message) else .response end' <<<"$state"
      return
    fi
    sleep 5
  done
  printf 'Still unresolved: %s\n' "$name" >&2
  return 1
}

cleanup_job() {
  local work=${1:?pass the saved run directory} current uid execution listing etag op
  uid=$(jq -er '.uid | select(type == "string" and length > 0)' "$work/created.json") || return 1
  execution=$(jq -er 'select(.outcome == "success") | .execution | select(type == "string" and length > 0)' "$work/recovery.json") || return 1
  current=$(api "$API/$RESOURCE") || return 1
  etag=$(jq -er --arg uid "$uid" 'select(.uid == $uid) | .etag | select(type == "string" and length > 0) | @uri' <<<"$current") || return 1
  listing=$(api "$API/$RESOURCE/executions?pageSize=10") || return 1
  jq -e --arg execution "$execution" \
    '(.nextPageToken // "") == "" and (.executions | length) == 1 and
     (.executions[0].name | split("/") | last) == $execution and
     (.executions[0].completionTime != null)' <<<"$listing" >/dev/null || return 1
  op=$(api --request DELETE "$API/$RESOURCE?etag=$etag") || return 1
  jq -er .name <<<"$op" > "$work/delete.op" || return 1
  wait_op "$(cat "$work/delete.op")" >/dev/null
}
