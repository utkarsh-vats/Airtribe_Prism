#!/usr/bin/env bash
# One command regenerates reports/verification.md (DESIGN §16):
#   dependency policy, ruff, pytest, smoke, load test (0 over-admission), routing eval.
# Needs a running gateway + mocks:  docker compose up -d --build
#   bash backend/scripts/verify.sh            (from the repo root; or from backend/)
# Env: URL (default http://127.0.0.1:8080), SMOKE_KEY, LOAD_KEY (rpm must be 10, see seed_keys.json)
set -u
cd "$(dirname "$0")/.."                      # backend/
ROOT=$(cd .. && pwd)
REPORTS="$ROOT/reports"
OUT="$REPORTS/verification.md"
URL=${URL:-http://127.0.0.1:8080}
SMOKE_KEY=${SMOKE_KEY:-prism-sk-search-1a2b3c}
LOAD_KEY=${LOAD_KEY:-prism-sk-free-7g8h9i}
export PATH="$PATH:${APPDATA:+$(cygpath "$APPDATA" 2>/dev/null)/Python/Python314/Scripts}"
PY=$(command -v python3 || command -v python)
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
mkdir -p "$REPORTS"

if ! curl -sf "$URL/health" >/dev/null; then
  echo "gateway not reachable at $URL - start it (docker compose up -d --build) and retry" >&2
  exit 2
fi

declare -a ROWS
fail=0
row() { ROWS+=("| $1 | $2 | $3 |"); [ "$2" = PASS ] || fail=1; }

# 1. dependency policy (uv.lock committed + frozen; no legacy libs; CI installs --frozen)
{
  [ -f uv.lock ] && echo "uv.lock present"
  bad=$(grep -iE '^\s*"(aioredis|python-jose|passlib|psycopg2[^"]*|requests)[>=<~! "]' pyproject.toml)
  [ -z "$bad" ] && echo "no forbidden direct dependency in pyproject.toml" || echo "FORBIDDEN: $bad"
  grep -rnE '^\s*(import|from) (requests|aioredis|jose|passlib|psycopg2)\b' app || echo "no forbidden import in app/"
  grep -n "uv sync --frozen" "$ROOT/.github/workflows/ci.yml"
  uv lock --check 2>&1 | tail -1
} > "$TMP/deps.txt" 2>&1
if [ -f uv.lock ] && ! grep -q "FORBIDDEN" "$TMP/deps.txt" && ! grep -qE "^app/" "$TMP/deps.txt" \
   && grep -q "uv sync --frozen" "$TMP/deps.txt" && ! grep -qi "error\|needs to be updated" "$TMP/deps.txt"; then
  row "Dependency policy (uv.lock frozen, no legacy libs)" PASS "see section 1"
else row "Dependency policy (uv.lock frozen, no legacy libs)" FAIL "see section 1"; fi

# 2. ruff + pytest
uv run ruff check > "$TMP/ruff.txt" 2>&1 && row "ruff" PASS "$(tail -1 "$TMP/ruff.txt")" || row "ruff" FAIL "$(tail -1 "$TMP/ruff.txt")"
uv run pytest -q > "$TMP/pytest.txt" 2>&1 && row "pytest (real Postgres + Redis)" PASS "$(tail -1 "$TMP/pytest.txt")" \
  || row "pytest (real Postgres + Redis)" FAIL "$(tail -1 "$TMP/pytest.txt")"

# 3. smoke (identical prompts hit the cache, so run once per cold cache is not required)
$PY scripts/smoke_test.py --url "$URL" --key "$SMOKE_KEY" > "$TMP/smoke.txt" 2>&1; smoke_rc=$?
sm=$(grep -E "passed,.*failed" "$TMP/smoke.txt" | tail -1 | sed 's/^ *//')
[ $smoke_rc -eq 0 ] && grep -q " 0 failed" "$TMP/smoke.txt" && row "smoke test" PASS "$sm" || row "smoke test" FAIL "$sm"

# 4. load test: wait for a fresh rate-limit minute first
sleep 62
$PY scripts/load_test.py --url "$URL" --key "$LOAD_KEY" --model fast --requests 30 --concurrency 10 --rpm-limit 10 > "$TMP/load.txt" 2>&1; load_rc=$?
ld=$(grep -E "Over-admission check|OVER-ADMISSION" "$TMP/load.txt" | head -1)
[ $load_rc -eq 0 ] && grep -q "check OK" "$TMP/load.txt" && row "load test (0 over-admission)" PASS "$ld" || row "load test (0 over-admission)" FAIL "$ld"

# 5. routing eval
uv run python -m app.cli eval-routing > "$TMP/routing.json" 2>"$TMP/routing.err"
rt=$($PY - "$TMP/routing.json" <<'EOF'
import json, sys
try:
    d = json.load(open(sys.argv[1]))
    ok = d["accuracy"] >= 0.80
    print(("PASS" if ok else "FAIL") + f"|auto {d['accuracy']:.2f} vs length baseline {d['baseline_length_accuracy']:.2f} ({d['correct']}/{d['total']})")
except Exception as e:  # noqa: BLE001
    print(f"FAIL|eval did not produce JSON: {e}")
EOF
)
row "routing eval (>= 0.80)" "${rt%%|*}" "${rt#*|}"
[ "${rt%%|*}" = PASS ] && cp "$TMP/routing.json" "$REPORTS/routing_eval.json"

{
  echo "# Verification report"
  echo
  echo "Generated $(date -u +%FT%TZ) by \`backend/scripts/verify.sh\` against $URL (commit $(git rev-parse --short HEAD 2>/dev/null || echo n/a)$([ -n "$(git status --porcelain 2>/dev/null)" ] && echo ", working tree dirty"))."
  echo
  echo "| Check | Result | Detail |"
  echo "|---|---|---|"
  printf '%s\n' "${ROWS[@]}"
  echo
  echo "## 1. Dependency policy"; echo '```'; cat "$TMP/deps.txt"; echo '```'
  echo "## 2. ruff / pytest"; echo '```'; cat "$TMP/ruff.txt"; tail -3 "$TMP/pytest.txt"; echo '```'
  echo "## 3. Smoke test"; echo '```'; cat "$TMP/smoke.txt"; echo '```'
  echo "## 4. Load test"; echo '```'; cat "$TMP/load.txt"; echo '```'
  echo "## 5. Routing eval"; echo '```'; $PY -c "import json,sys;d=json.load(open(sys.argv[1]));d.pop('cases',None);print(json.dumps(d,indent=2))" "$TMP/routing.json" 2>&1; echo '```'
} > "$OUT"

echo "wrote $OUT"; printf '%s\n' "${ROWS[@]}"
exit $fail
