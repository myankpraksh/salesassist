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

# The staff web app: Google client id, the managers who are always allowed in, and the cookie
# secret. Each keeps the value already on the Cloud Run service when not given here, so a
# deploy never signs everybody out.
PY=""
# Git Bash on Windows has no working python3; fall back to uv's Python.
for candidate in "python3" "python" "uv run --no-project --quiet python"; do
  if $candidate -c 'import sys' >/dev/null 2>&1; then PY="$candidate"; break; fi
done
CURRENT_ENV="$(gcloud run services describe "$SERVICE" --region "$REGION" --format=json 2>/dev/null |
  ${PY:-python3} -c 'import json,sys; env=json.load(sys.stdin)["spec"]["template"]["spec"]["containers"][0].get("env",[]); print(json.dumps({e["name"]: e.get("value","") for e in env}))' 2>/dev/null || echo '{}')"
current() { # name -> value on the service, or empty
  ${PY:-python3} -c 'import json,sys; print(json.loads(sys.argv[1]).get(sys.argv[2],""))' "$CURRENT_ENV" "$1" 2>/dev/null || true
}
GOOGLE_CLIENT_ID="${GOOGLE_CLIENT_ID:-$(current GOOGLE_CLIENT_ID)}"
BOOTSTRAP_MANAGERS="${BOOTSTRAP_MANAGERS:-$(current BOOTSTRAP_MANAGERS)}"
SESSION_SECRET="${SESSION_SECRET:-$(current SESSION_SECRET)}"
SESSION_SECRET="${SESSION_SECRET:-$(openssl rand -hex 32)}"
STORE_TZ="${STORE_TZ:-$(current STORE_TZ)}"
STORE_TZ="${STORE_TZ:-Asia/Kolkata}"
ENV_VARS="${ENV_VARS},SESSION_SECRET=${SESSION_SECRET},STORE_TZ=${STORE_TZ}"
if [ -n "$GOOGLE_CLIENT_ID" ]; then ENV_VARS="${ENV_VARS},GOOGLE_CLIENT_ID=${GOOGLE_CLIENT_ID}"; fi
if [ -n "$BOOTSTRAP_MANAGERS" ]; then ENV_VARS="${ENV_VARS},BOOTSTRAP_MANAGERS=${BOOTSTRAP_MANAGERS}"; fi
if [ -z "$GOOGLE_CLIENT_ID" ] || [ -z "$BOOTSTRAP_MANAGERS" ]; then
  echo "NOTE: set GOOGLE_CLIENT_ID and BOOTSTRAP_MANAGERS (comma separated emails) to let people sign in to /staff."
fi

# Use the knowledge data store if already configured or created by setup_knowledge.sh.
DATA_STORE="projects/${PROJECT}/locations/global/collections/default_collection/dataStores/salesassist-knowledge"
if [ -n "$(current KNOWLEDGE_DATA_STORE)" ] || curl -sS "https://discoveryengine.googleapis.com/v1/${DATA_STORE}" \
  -H "Authorization: Bearer $(gcloud auth print-access-token)" \
  -H "X-Goog-User-Project: ${PROJECT}" | grep -q '"name"'; then
  echo "== Using the knowledge data store"
  ENV_VARS="${ENV_VARS},KNOWLEDGE_DATA_STORE=${DATA_STORE}"
fi

# BOOTSTRAP_MANAGERS holds commas, so the variables are separated with | instead (gcloud's ^|^ syntax).
ENV_ARG="^|^$(printf '%s' "$ENV_VARS" | sed 's/,\([A-Z][A-Z_]*=\)/|\1/g')"

echo "== Building and deploying (a few minutes)"
gcloud run deploy "$SERVICE" --source . --region "$REGION" \
  --service-account "$SA" --allow-unauthenticated \
  --memory 1Gi --cpu 1 --timeout 3600 --concurrency 20 --max-instances 1 \
  --set-env-vars "$ENV_ARG"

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
echo "Staff app:        ${URL}/staff"
echo "MCP server:       ${URL}/mcp/  (header X-Staff-Key)"
