#!/usr/bin/env bash
# Start the container stack, send one document from object storage through Inngest, approve it through
# the review API, then check the approved record in PostgreSQL and find it through the search API.
# Uses its own project name, ports and volumes, removed at the end.
set -euo pipefail
cd "$(dirname "$0")/.."

export COMPOSE_PROJECT_NAME=agentic-smoke API_PORT="${API_PORT:-18000}" INNGEST_PORT="${INNGEST_PORT:-18288}" S3_PORT="${S3_PORT:-18333}"
# Ignore .env and the caller's settings: the test must never use a real model or key.
export AGENTIC_LLM_PROVIDER=stub OPENAI_API_KEY='' AGENTIC_REVIEW_API_KEYS='[]'
compose() { docker compose --env-file /dev/null "$@"; }
finish() {
    local status=$?
    [ "$status" -eq 0 ] || compose logs --tail 40 migrate api inngest storage
    compose down --volumes --timeout 3 >/dev/null 2>&1
    exit "$status"
}
trap finish EXIT

created="$(docker run --rm agentic-platform-api agentic-create-key --reviewer-id smoke --tenant-id acme)"
key="$(grep -o 'rvw_[A-Za-z0-9_-]*' <<<"$created")"
AGENTIC_REVIEW_API_KEYS="[$(grep -o '{.*}' <<<"$created")]"

compose up --detach --wait --quiet-pull api inngest

curl --fail --silent "http://127.0.0.1:$API_PORT/health"; echo
code="$(curl --silent --output /dev/null --write-out '%{http_code}' "http://127.0.0.1:$API_PORT/api/reviews")"
[ "$code" = 401 ] || { echo "expected 401 without a reviewer key, got $code" >&2; exit 1; }

canonical=s3://documents/canonical/sample.v1.canonical.json
compose exec -T api python -c 'import fsspec, sys
with fsspec.open(sys.argv[1], "wb") as file:
    file.write(sys.stdin.buffer.read())' "$canonical" < examples/sample_canonical.json

reviews="http://127.0.0.1:$API_PORT/api/reviews"
review=""
for attempt in $(seq 30); do
    # Inngest drops events that arrive before it has registered the API's functions.
    if [ $((attempt % 10)) -eq 1 ]; then
        compose exec -T api platform-inngest-send --fresh --canonical "$canonical" >/dev/null
    fi
    review="$(curl --fail --silent -H "Authorization: Bearer $key" "$reviews" \
        | python3 -c 'import json, sys; print(next((r["review_id"] for r in json.load(sys.stdin)), ""))')"
    [ -z "$review" ] || break
    sleep 1
done
[ -n "$review" ] || { echo "no review was requested" >&2; exit 1; }
echo "review requested: $review"
sleep 2  # let the workflow start waiting for the decision

curl --fail --silent -H "Authorization: Bearer $key" -H 'content-type: application/json' \
    -d '{"decision": "APPROVED"}' "$reviews/$review/decision"; echo

query="SELECT approved_by FROM approved_document_intelligence"
for _ in $(seq 30); do
    approved="$(compose exec -T postgres psql -U agentic -Atc "$query")"
    [ "$approved" != smoke ] || break
    sleep 1
done
[ "$approved" = smoke ] || { echo "the approval never reached PostgreSQL" >&2; exit 1; }
echo "approved record stored, approved by: $approved"

search="conveyor purchase order"
for _ in $(seq 30); do
    found="$(curl --fail --silent -H "Authorization: Bearer $key" -H 'content-type: application/json' \
        -d '{"query": "'"$search"'"}' "http://127.0.0.1:$API_PORT/api/search")"
    [ "$found" = "[]" ] || { echo "found by search: $found"; exit 0; }
    sleep 1
done
echo "the approved document never became searchable" >&2
exit 1
