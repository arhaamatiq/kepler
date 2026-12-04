#!/usr/bin/env bash
# With the Compose stack up: send one disruption and confirm that a single
# trace in Jaeger carries spans from both the backend and the solver.
set -euo pipefail

base=${KEPLER_API:-http://localhost:8080}
jaeger=${JAEGER_API:-http://localhost:16686}

scenario=$(curl -sf "$base/v1/scenarios" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["id"])')
now=$(curl -sf "$base/v1/scenarios/$scenario/plan" | python3 -c 'import json,sys; print(json.load(sys.stdin)["now_s"])')
satellite=$(curl -sf "$base/v1/scenarios/$scenario/fleet" |
  python3 -c 'import json,sys; print(max(json.load(sys.stdin)["satellites"], key=lambda s: s["observations_ahead"])["satellite"])')
curl -sf -X POST "$base/v1/scenarios/$scenario/disruptions" -H 'Content-Type: application/json' \
  -d "{\"type\":\"outage\",\"time_s\":$((now + 30)),\"satellites\":[\"$satellite\"],\"until_s\":$((now + 90))}" >/dev/null

sleep 5 # spans are exported in batches
python3 - "$jaeger/api/traces?service=kepler-backend&operation=replan&limit=5&lookback=5m" <<'PY'
import json
import sys
import urllib.request

traces = json.load(urllib.request.urlopen(sys.argv[1]))["data"]
assert traces, "no replan trace found in Jaeger"
best = max(traces, key=lambda t: len(t["spans"]))
service = lambda span: best["processes"][span["processID"]]["serviceName"]
services = sorted({service(s) for s in best["spans"]})
print("trace", best["traceID"], "has", len(best["spans"]), "spans across", services)
for span in sorted(best["spans"], key=lambda s: s["startTime"]):
    print("  %-16s %-46s %8.2f ms" % (service(span), span["operationName"], span["duration"] / 1000))
assert {"kepler-backend", "kepler-solver"} <= set(services), "trace does not span both services"
PY
