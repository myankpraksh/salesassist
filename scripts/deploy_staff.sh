#!/usr/bin/env bash
# Deploys the staff agent to Agent Runtime and, if an app ID is given, adds it
# to the Gemini Enterprise app. Run scripts/deploy.sh first.
# Usage: bash scripts/deploy_staff.sh PROJECT_ID [GEMINI_APP_ID]
set -euo pipefail

PROJECT="${1:?Usage: bash scripts/deploy_staff.sh PROJECT_ID [GEMINI_APP_ID]}"
APP_ID="${2:-}"
REGION="us-central1"
SA="salesassist-run@${PROJECT}.iam.gserviceaccount.com"
CLI=(uvx --from "google-agents-cli==1.18.0" agents-cli)
cd "$(dirname "$0")/.."

gcloud config set project "$PROJECT"
command -v uvx >/dev/null 2>&1 || { pip install --user --quiet uv && export PATH="$HOME/.local/bin:$PATH"; }

# The staff agent only sees what the shopper app writes to Firestore.
if gcloud run services describe salesassist --region "$REGION" --format=json 2>/dev/null |
  tr -d ' \n' | grep -q '"name":"STORE_BACKEND","value":"memory"'; then
  echo "The shopper app is running with STORE_BACKEND=memory, so the staff agent"
  echo "would see no requests or visits. Run: bash scripts/deploy.sh $PROJECT"
  exit 1
fi

# One copy of the store, systems and services code, shared with the shopper app.
rm -rf staff/app/store staff/app/systems staff/app/services
cp -r app/store staff/app/store
cp -r app/systems staff/app/systems
cp -r app/services staff/app/services
rm -f staff/.env

ENV_VARS="GOOGLE_GENAI_USE_ENTERPRISE=TRUE,STORE_BACKEND=firestore,STORE_PROJECT=${PROJECT}"
if [ -n "${STAFF_MODEL:-}" ]; then ENV_VARS="${ENV_VARS},STAFF_MODEL=${STAFF_MODEL}"; fi
DATA_STORE="projects/${PROJECT}/locations/global/collections/default_collection/dataStores/salesassist-knowledge"
if curl -sS "https://discoveryengine.googleapis.com/v1/${DATA_STORE}" \
  -H "Authorization: Bearer $(gcloud auth print-access-token)" \
  -H "X-Goog-User-Project: ${PROJECT}" | grep -q '"name"'; then
  ENV_VARS="${ENV_VARS},KNOWLEDGE_DATA_STORE=${DATA_STORE}"
fi

# Use the store's MCP server on Cloud Run for catalogue, stock and offers.
SHOP="$(gcloud run services describe salesassist --region "$REGION" --format=json 2>/dev/null |
  python3 -c 'import json,sys
s=json.load(sys.stdin)
env={e["name"]:e.get("value","") for e in s["spec"]["template"]["spec"]["containers"][0].get("env",[])}
if env.get("STAFF_KEY"):
    print("STORE_MCP_URL=" + s["status"]["url"] + "/mcp/,STAFF_KEY=" + env["STAFF_KEY"])' || true)"
if [ -n "$SHOP" ]; then
  ENV_VARS="${ENV_VARS},${SHOP}"
fi

cd staff
echo "== Deploying to Agent Runtime (several minutes)"
"${CLI[@]}" deploy --project "$PROJECT" --region "$REGION" --no-confirm-project \
  --service-account "$SA" --env-vars "$ENV_VARS" --memory 2Gi --max-instances 2

if [ -z "$APP_ID" ]; then
  echo
  echo "Deployed. To add it to Gemini Enterprise, list your apps with:"
  echo "  ${CLI[*]} publish gemini --list"
  echo "then run this script again with the app ID."
  exit 0
fi

NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"

# Accept a short app ID or the full resource name.
case "$APP_ID" in
  projects/*) ;;
  *) APP_ID="projects/${NUMBER}/locations/global/collections/default_collection/engines/${APP_ID}" ;;
esac

echo "== Letting Gemini Enterprise call the agent"
for role in roles/aiplatform.user roles/aiplatform.viewer; do
  gcloud projects add-iam-policy-binding "$PROJECT" --condition=None --quiet --role "$role" \
    --member "serviceAccount:service-${NUMBER}@gcp-sa-discoveryengine.iam.gserviceaccount.com" >/dev/null ||
    echo "Could not grant $role to the Gemini Enterprise service agent. Create the app first."
done

echo "== Adding to Gemini Enterprise"
"${CLI[@]}" publish gemini --gemini-app-id "$APP_ID" \
  --display-name "SalesAssist for staff" \
  --description "Stock, offers, shopper help requests and why shoppers did not buy" \
  --tool-description "Answers store staff questions from store systems" \
  --registration-type adk
