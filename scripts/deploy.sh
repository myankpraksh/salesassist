#!/usr/bin/env bash
# Deploys SalesAssist to Cloud Run. Safe to run again after code changes.
# Usage (Cloud Shell): bash scripts/deploy.sh YOUR_PROJECT_ID
set -euo pipefail

PROJECT="${1:?Usage: bash scripts/deploy.sh PROJECT_ID}"
REGION="us-central1"
# Set STORE_BACKEND=memory to run without Firestore; LIVE_VOICE= for the default voice.
STORE_BACKEND="${STORE_BACKEND:-firestore}"
LIVE_VOICE="${LIVE_VOICE-Aoede}"
SERVICE="salesassist"
SA_NAME="salesassist-run"
SA="${SA_NAME}@${PROJECT}.iam.gserviceaccount.com"
cd "$(dirname "$0")/.."

gcloud config set project "$PROJECT"

echo "== Turning on Google Cloud APIs"
gcloud services enable aiplatform.googleapis.com run.googleapis.com \
  cloudbuild.googleapis.com artifactregistry.googleapis.com \
  firestore.googleapis.com discoveryengine.googleapis.com \
  cloudtrace.googleapis.com logging.googleapis.com iam.googleapis.com

echo "== Firestore database"
gcloud firestore databases describe --database="(default)" >/dev/null 2>&1 ||
  gcloud firestore databases create --location="$REGION"

echo "== Service account for the app"
gcloud iam service-accounts describe "$SA" >/dev/null 2>&1 ||
  gcloud iam service-accounts create "$SA_NAME" --display-name="SalesAssist"
# A new service account takes a few seconds to appear.
sleep 15
# Only add what is missing: repeated policy writes hit IAM's rate limit.
HAVE="$(gcloud projects get-iam-policy "$PROJECT" --flatten='bindings[].members' \
  --format='value(bindings.role,bindings.members)' | tr -d '\r')"
grant() { # member role
  grep -qF "$2"$'\t'"$1" <<<"$HAVE" ||
    gcloud projects add-iam-policy-binding "$PROJECT" --member="$1" --role="$2" \
      --condition=None >/dev/null
}
for role in roles/aiplatform.user roles/aiplatform.sessionUser roles/datastore.user roles/discoveryengine.viewer roles/serviceusage.serviceUsageConsumer roles/logging.logWriter roles/cloudtrace.agent; do
  grant "serviceAccount:$SA" "$role"
done

echo "== Letting Cloud Build deploy from source"
NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
grant "serviceAccount:${NUMBER}-compute@developer.gserviceaccount.com" roles/run.builder

ENV_VARS="GOOGLE_GENAI_USE_ENTERPRISE=TRUE,GOOGLE_CLOUD_PROJECT=${PROJECT},GOOGLE_CLOUD_LOCATION=${REGION},STORE_BACKEND=${STORE_BACKEND},LIVE_VOICE=${LIVE_VOICE}"

# Model names can be changed without editing code, e.g. LIVE_MODEL=... bash scripts/deploy.sh ID
for name in LIVE_MODEL LIVE_LOCATION SUMMARY_MODEL; do
  if [ -n "${!name:-}" ]; then ENV_VARS="${ENV_VARS},${name}=${!name}"; fi
done

# Keep the same staff key across deploys.
STAFF_KEY="${STAFF_KEY:-$(gcloud run services describe "$SERVICE" --region "$REGION" --format=json 2>/dev/null |
  python3 -c 'import json,sys; env=json.load(sys.stdin)["spec"]["template"]["spec"]["containers"][0].get("env",[]); print(next((e.get("value","") for e in env if e["name"]=="STAFF_KEY"),""))' 2>/dev/null || true)}"
STAFF_KEY="${STAFF_KEY:-$(openssl rand -hex 8)}"
ENV_VARS="${ENV_VARS},STAFF_KEY=${STAFF_KEY}"

# Use the knowledge data store if scripts/setup_knowledge.sh has created it.
DATA_STORE="projects/${PROJECT}/locations/global/collections/default_collection/dataStores/salesassist-knowledge"
if curl -sS "https://discoveryengine.googleapis.com/v1/${DATA_STORE}" \
  -H "Authorization: Bearer $(gcloud auth print-access-token)" \
  -H "X-Goog-User-Project: ${PROJECT}" | grep -q '"name"'; then
  echo "== Using the knowledge data store"
  ENV_VARS="${ENV_VARS},KNOWLEDGE_DATA_STORE=${DATA_STORE}"
fi

echo "== Building and deploying (a few minutes)"
gcloud run deploy "$SERVICE" --source . --region "$REGION" \
  --service-account "$SA" --allow-unauthenticated \
  --memory 1Gi --cpu 1 --timeout 3600 --concurrency 20 --max-instances 1 \
  --set-env-vars "$ENV_VARS"

URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')"
echo
if [ "$STORE_BACKEND" = "firestore" ]; then
  echo "== Checking Firestore"
  command -v uv >/dev/null 2>&1 || { pip install --user --quiet uv && export PATH="$HOME/.local/bin:$PATH"; }
  uv run python scripts/check_firestore.py "$PROJECT" ||
    echo "Firestore check failed. Send me the lines above."
fi
echo
echo "Shopper (phone):  ${URL}/d/34"
echo "QR codes:         ${URL}/qr"
echo "Rep screen:       ${URL}/rep?key=${STAFF_KEY}"
echo "Manager screen:   ${URL}/manager?key=${STAFF_KEY}"
echo "MCP server:       ${URL}/mcp/  (header X-Staff-Key)"
