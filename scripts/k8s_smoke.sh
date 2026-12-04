#!/usr/bin/env bash
# Smoke test against a running cluster: send one disruption through the
# deployed stack and check that it was committed and audited.
set -euo pipefail

context=${KUBE_CONTEXT:-kind-kepler}
# Any free local port: a fixed one may already belong to something else, and
# the test would then be talking to that.
port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
kubectl --context "$context" -n kepler port-forward svc/backend "$port":8080 >/dev/null 2>&1 &
forward=$!
trap 'kill $forward 2>/dev/null || true' EXIT

base=http://localhost:$port
for _ in $(seq 1 60); do
  curl -sf -o /dev/null "$base/v1/scenarios" && break
  kill -0 $forward 2>/dev/null || { echo "port-forward to the backend exited"; exit 1; }
  sleep 1
done

scenario=$(curl -sf "$base/v1/scenarios" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["id"])')
satellite=$(curl -sf "$base/v1/scenarios/$scenario/fleet" |
  python3 -c 'import json,sys; print(max(json.load(sys.stdin)["satellites"], key=lambda s: s["observations_ahead"])["satellite"])')
now=$(curl -sf "$base/v1/scenarios/$scenario/plan" | python3 -c 'import json,sys; print(json.load(sys.stdin)["now_s"])')
key=$(python3 -c 'import uuid; print(uuid.uuid4())')

curl -sf -X POST "$base/v1/scenarios/$scenario/disruptions" \
  -H 'Content-Type: application/json' -H "Idempotency-Key: $key" \
  -d "{\"type\":\"outage\",\"time_s\":$((now + 60)),\"satellites\":[\"$satellite\"]}" >/dev/null

for _ in $(seq 1 100); do
  outcome=$(curl -s "$base/v1/events/$key" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("outcome",""))' 2>/dev/null || true)
  [ "$outcome" = committed ] && break
  sleep 0.2
done
[ "$outcome" = committed ] || { echo "event was not committed (outcome: ${outcome:-none})"; exit 1; }

curl -sf "$base/v1/scenarios/$scenario/audit/verify" | python3 -c '
import json, sys
check = json.load(sys.stdin)
assert check["intact"] and check["entries"] >= 1, check
print("committed and audited:", check)'
