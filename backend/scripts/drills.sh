#!/usr/bin/env bash
# Failover drills against a running gateway + mock providers. Resets mock faults on exit.
#   URL=http://localhost:8080 KEY=<virtual key> bash scripts/drills.sh
URL=${URL:-http://localhost:8080}
KEY=${KEY:?set KEY to a virtual key with the fast alias, rpm >= 15 and budget}
ALPHA=${ALPHA:-http://localhost:9001}
BETA=${BETA:-http://localhost:9002}
HDR=$(mktemp)
RESET='{"mode":"ok","fail_rate":0,"latency_ms":0}'

reset() {
  curl -s -X POST "$ALPHA/admin/config" -d "$RESET" >/dev/null
  curl -s -X POST "$BETA/admin/config" -d "$RESET" >/dev/null
}
trap 'reset; rm -f "$HDR"' EXIT

n=0
send() { # prints: status provider fallback elapsed_s
  n=$((n + 1))
  local out code t
  out=$(curl -s -o /dev/null -D "$HDR" -w '%{http_code} %{time_total}' -X POST "$URL/v1/chat/completions" \
    -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
    -d "{\"model\":\"fast\",\"messages\":[{\"role\":\"user\",\"content\":\"drill $RANDOM-$n: what is a queue?\"}]}")
  code=${out% *}; t=${out#* }
  printf '  status=%s provider=%s fallback=%s elapsed=%ss\n' "$code" \
    "$(tr -d '\r' <"$HDR" | grep -i '^x-prism-provider:' | cut -d' ' -f2)" \
    "$(tr -d '\r' <"$HDR" | grep -i '^x-prism-fallback:' | cut -d' ' -f2)" "$t"
}

reset
echo "== baseline (alpha healthy)"; send
echo "== alpha down";  curl -s -X POST "$ALPHA/admin/config" -d '{"mode":"down"}' >/dev/null; send
echo "== alpha slow (latency 3000 ms)"; curl -s -X POST "$ALPHA/admin/config" -d '{"mode":"ok","latency_ms":3000}' >/dev/null; send
echo "== alpha flaky (fail_rate 0.3), 10 requests"
curl -s -X POST "$ALPHA/admin/config" -d '{"mode":"ok","latency_ms":0,"fail_rate":0.3}' >/dev/null
for _ in $(seq 10); do send; done
echo "== alpha restored"; reset; send
