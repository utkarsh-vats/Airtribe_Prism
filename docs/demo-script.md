# Demo script

A recorded walkthrough is at [`demo/demo.mp4`](demo/demo.mp4).

The brief's 10-step demo flow, run against production (`https://api-prism.obtuse.in`, console `https://prism.obtuse.in`). No key appears in this file: export them first.

```bash
export API=https://api-prism.obtuse.in
export PRISM_KEY=...      # a key created in the console (Overview > Create key): allowlist = every alias, cache on, RPM >= 60, budget >= $5
export FREE_KEY=...       # the seeded `free-tier` tenant key (rpm 10), from backend/data/seed_keys.json
export BUDGET_KEY=...     # the seeded `budget-demo` tenant key, same file
export SMOKE_KEY=...      # the seeded `search` tenant key, same file
```

The seeded keys are public starter data; use them only for steps 6, 7 and 10 (they have fixed limits the demo needs). Everything else uses `$PRISM_KEY`. `-N` disables curl's buffering; `-D -` prints response headers. Pretty headers only: `... -D - -o /dev/null | grep -i '^x-prism'`.

Helper used below:

```bash
ask() {   # ask <alias> <prompt> [extra json]  -> headers + body
  curl -sS -D - "$API/v1/chat/completions" -H "Authorization: Bearer $PRISM_KEY" -H "Content-Type: application/json" \
    -d "{\"model\":\"$1\",\"messages\":[{\"role\":\"user\",\"content\":\"$2\"}]${3:+,$3}}"
}
```

## Before recording

On the home server (prod project directory): `docker compose exec gateway python -m app.cli reset-demo` (re-arms the budget-demo key) and `docker compose exec gateway python -m app.cli purge-refusals`. Make sure both mocks are healthy (`{"mode": "ok"}`, see step 8).

## 1. Both providers up, gateway healthy

```bash
curl -s $API/health
curl -s $API/v1/models -H "Authorization: Bearer $PRISM_KEY" | python -m json.tool | head -20
# on the server (load the prod env first: set -a; . /etc/prism/prod.env; set +a):
curl -s http://127.0.0.1:$PRISM_ALPHA_PORT/health ; curl -s http://127.0.0.1:$PRISM_BETA_PORT/health
```
Show in the console Overview: the **Provider health** panel, both mocks `healthy`.

## 2. Non-streaming request on `fast`

```bash
ask fast "How do I reset my password on the dashboard?" | grep -iE '^(HTTP|x-prism)|"content"'
```
Point at: `x-prism-provider: alpha`, `x-prism-cache: miss`, `x-prism-cost-usd` (billed, 10% margin), `x-prism-request-id`.

## 3. Streaming, token by token

```bash
curl -sN $API/v1/chat/completions -H "Authorization: Bearer $PRISM_KEY" -H "Content-Type: application/json" \
  -d '{"model":"fast","stream":true,"messages":[{"role":"user","content":"Write a short note about caching."}]}'
```
Chunks print as they arrive and end with `data: [DONE]`. Timing evidence: `PRISM_KEY=$PRISM_KEY python scripts/stream_timing.py $API fast` (see `reports/streaming_public.txt`: median gap 17.9 ms; the first ~6 chunks arrive together at ~1.1 s, then ~20 ms apart).
**Playground:** open the console Playground, paste the key, alias `fast`, stream on, and watch tokens and the headers panel.

## 4. Cache: repeat, then paraphrase

```bash
ask fast "How do I reset my password on the dashboard?" | grep -iE '^x-prism-(cache|cost)'     # repeat
ask fast "What are the steps to reset my dashboard password?" | grep -iE '^x-prism-(cache|cost)' # paraphrase
```
Both show `x-prism-cache: hit`, `x-prism-cost-usd: 0`. (A repeat sent within a fraction of a second after the first can still miss: the store lands just after the response. Wait a second.) Contrast: `ask fast "Refund order #123"` then `ask fast "Refund order #456"` is two misses (identifier guard).
**Playground:** send the same prompt twice, see `x-prism-cache` change.

## 5. `auto` routing: short-but-hard vs long-but-trivial

```bash
ask auto "Prove that the square root of 2 is irrational." | grep -iE '^x-prism-(route|provider)'
ask auto "Here is our on-call roster for the next two weeks: Monday - Priya, Tuesday - Chen, Wednesday - Amara, Thursday - Diego, Friday - Fatima, Saturday - Lukas, Sunday - Mei, next Monday - Tom, next Tuesday - Sara, next Wednesday - Ravi, next Thursday - Ana, next Friday - Kofi, next Saturday - Elif, next Sunday - Jonas. Who is on call this Thursday?" | grep -iE '^x-prism-(route|provider)'
(cd backend && uv run python -m app.cli eval-routing | python -c "import sys,json; d=json.load(sys.stdin); print(d['correct'],'/',d['total'],d['accuracy'],'baseline',d['baseline_length_accuracy'])")
```
The proof lands on `x-prism-route: smart`, the roster on `fast`; eval 19/20 = 0.95 vs 0.60 length baseline (`reports/routing_eval.json`). The reason per decision is in Logs (`route_reason`).

## 6. Burst past a rate limit

```bash
seq 1 25 | xargs -P 10 -I{} curl -s -o /dev/null -w "%{http_code}\n" $API/v1/chat/completions \
  -H "Authorization: Bearer $FREE_KEY" -H "Content-Type: application/json" \
  -d '{"model":"fast","messages":[{"role":"user","content":"ping {}"}]}' | sort | uniq -c
```
About 10 × `200` and the rest `429` (rate_limit_exceeded, with `Retry-After`). Wait 60 s between runs.

## 7. Budget exhaustion

```bash
for i in 1 2; do curl -s -o /dev/null -w "%{http_code}\n" $API/v1/chat/completions -H "Authorization: Bearer $BUDGET_KEY" \
  -H "Content-Type: application/json" -d "{\"model\":\"fast\",\"messages\":[{\"role\":\"user\",\"content\":\"budget probe $i\"}]}"; done
curl -s $API/v1/chat/completions -H "Authorization: Bearer $BUDGET_KEY" -H "Content-Type: application/json" \
  -d '{"model":"fast","messages":[{"role":"user","content":"budget probe 3"}]}'
```
First call `200`, second `402`, body `{"error": {"type": "insufficient_quota", "code": "budget_exceeded", ...}}`. Re-arm afterwards with `reset-demo` (server).

## 8. Failover: take alpha down live

On the server (same env loaded as in step 1):

```bash
curl -s -X POST http://127.0.0.1:$PRISM_ALPHA_PORT/admin/config -H 'Content-Type: application/json' -d '{"mode":"down"}'
```
From anywhere:

```bash
ask fast "Name three uses of a message queue, but fresh: $(date +%s)" | grep -iE '^(HTTP|x-prism-(provider|fallback))'
```
`x-prism-provider: beta`, `x-prism-fallback: true`. In the console, **Provider health** shows alpha's error rate climb (and `degraded` once it passes 50%); Logs shows `fallback` rows. Restore: `... -d '{"mode":"ok"}'`, then the same request is served by alpha again with `x-prism-fallback: false`. (The prompt includes a timestamp so the cache cannot answer for it.)

## 9. Ops console

Open https://prism.obtuse.in, log in as admin:
- **Overview:** usage by key, budget gauges, cache hit rate, spend by day, provider health, create/disable a key (the raw key is shown once).
- **Logs:** recent requests, filter by key and status, open a row for the detail (route reason, fallback, escalated, provider cost).
- **Playground:** `auto` routing and the escalation below.

## 10. Smoke test and load test

```bash
python backend/scripts/smoke_test.py --url $API --key $SMOKE_KEY | tail -5
python backend/scripts/load_test.py --url $API --key $FREE_KEY --model fast --requests 30 --concurrency 10 --rpm-limit 10 | tail -12
```
Smoke: all pass. Load: `Over-admission check OK: 10 accepted <= limit 10`. Wait 60 s since step 6 so the limit window is fresh. The generated summary with every check: `reports/verification.md` (`bash backend/scripts/verify.sh`).

## Extras (Playground)

**Refusal escalation.** Alias `fast`, prompt `Please summarise this [refuse]`: the small mock refuses, the gateway retries on `smart`, you get an answer with `x-prism-escalated: true` and a cost that is the sum of both attempts. From the shell:

```bash
ask fast "Please summarise this [refuse]" | grep -iE '^x-prism-(escalated|provider|cost)|"content"'
```
Logs shows the row with `escalated` and `route_reason: escalated: refusal` (with `auto`: `<reason> → escalated: refusal`, `x-prism-route: smart`). A key whose allowlist lacks `smart` gets the refusal unchanged; streams never escalate.

**Named aliases.** Playground alias `hermes`, `daedalus`, `thoth`, `athena`, `argus` (OpenRouter-backed; with an empty OpenRouter balance the chain falls through to Gemini, then to the mock).

**Key management.** Overview > Create key, then use the key in the Playground ("Use in Playground"); Disable it and the next request returns 401.
