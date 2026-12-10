#!/usr/bin/env bash
# Puts the spec sheets and offer terms into a Gemini Enterprise data store
# (Agent Search). Safe to run again after documents change.
# Usage (Cloud Shell): bash scripts/setup_knowledge.sh YOUR_PROJECT_ID
set -euo pipefail

PROJECT="${1:?Usage: bash scripts/setup_knowledge.sh PROJECT_ID}"
STORE="salesassist-knowledge"
BUCKET="gs://${PROJECT}-salesassist-knowledge"
BASE="https://discoveryengine.googleapis.com/v1/projects/${PROJECT}/locations/global/collections/default_collection"
cd "$(dirname "$0")/.."

gcloud config set project "$PROJECT"
gcloud services enable discoveryengine.googleapis.com storage.googleapis.com

api() { # method url [json]
  curl -sS --fail-with-body -X "$1" "$2" \
    -H "Authorization: Bearer $(gcloud auth print-access-token)" \
    -H "X-Goog-User-Project: ${PROJECT}" \
    -H "Content-Type: application/json" ${3:+-d "$3"}
}

echo "== Uploading documents"
gcloud storage buckets describe "$BUCKET" >/dev/null 2>&1 ||
  gcloud storage buckets create "$BUCKET" --location=us-central1 --uniform-bucket-level-access
gcloud storage cp knowledge/*.html "$BUCKET/"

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

echo "== Importing (indexing takes a few minutes)"
api POST "${BASE}/dataStores/${STORE}/branches/default_branch/documents:import" "{
  \"gcsSource\": {\"inputUris\": [\"${BUCKET}/*.html\"], \"dataSchema\": \"content\"},
  \"reconciliationMode\": \"FULL\"
}"
echo
echo "Done. Now run: bash scripts/deploy.sh ${PROJECT}"
