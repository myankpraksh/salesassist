#!/usr/bin/env bash
# Creates the Gemini Enterprise data store (Agent Search) the shopper agent searches.
# The documents come from the knowledge service: after this, run
#   STORE_BACKEND=firestore uv run python scripts/sync_knowledge.py PROJECT_ID
# Safe to run again.
# Usage (Cloud Shell): bash scripts/setup_knowledge.sh YOUR_PROJECT_ID
set -euo pipefail

PROJECT="${1:?Usage: bash scripts/setup_knowledge.sh PROJECT_ID}"
STORE="salesassist-knowledge"
BASE="https://discoveryengine.googleapis.com/v1/projects/${PROJECT}/locations/global/collections/default_collection"
cd "$(dirname "$0")/.."

gcloud config set project "$PROJECT"
gcloud services enable discoveryengine.googleapis.com

api() { # method url [json]
  curl -sS --fail-with-body -X "$1" "$2" \
    -H "Authorization: Bearer $(gcloud auth print-access-token)" \
    -H "X-Goog-User-Project: ${PROJECT}" \
    -H "Content-Type: application/json" ${3:+-d "$3"}
}

echo "== Data store"
if ! api GET "${BASE}/dataStores/${STORE}" | grep -q '"name"'; then
  api POST "${BASE}/dataStores?dataStoreId=${STORE}" '{
    "displayName": "SalesAssist knowledge",
    "industryVertical": "GENERIC",
    "solutionTypes": ["SOLUTION_TYPE_SEARCH"],
    "contentConfig": "CONTENT_REQUIRED",
    "documentProcessingConfig": {
      "chunkingConfig": {"layoutBasedChunkingConfig": {"chunkSize": 500, "includeAncestorHeadings": true}},
      "defaultParsingConfig": {"layoutParsingConfig": {}}
    }
  }'
  echo
  sleep 30
fi

echo "Data store ready. Now load the documents:"
echo "  STORE_BACKEND=firestore uv run python scripts/sync_knowledge.py ${PROJECT}"
echo "then: bash scripts/deploy.sh ${PROJECT}"
