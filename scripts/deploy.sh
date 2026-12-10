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
for role in roles/aiplatform.user roles/datastore.user roles/logging.logWriter roles/cloudtrace.agent; do
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member="serviceAccount:$SA" --role="$role" --condition=None >/dev/null
done

echo "== Letting Cloud Build deploy from source"
NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
gcloud projects add-iam-policy-binding "$PROJECT" \
  --member="serviceAccount:${NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/run.builder" --condition=None >/dev/null

echo "== Building and deploying (a few minutes)"
gcloud run deploy "$SERVICE" --source . --region "$REGION" \
  --service-account "$SA" --allow-unauthenticated \
  --memory 1Gi --cpu 1 --timeout 3600 --concurrency 20 --max-instances 1 \
  --set-env-vars "GOOGLE_GENAI_USE_ENTERPRISE=TRUE,GOOGLE_CLOUD_PROJECT=${PROJECT},GOOGLE_CLOUD_LOCATION=${REGION},STORE_BACKEND=${STORE_BACKEND},LIVE_VOICE=${LIVE_VOICE}"

URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')"
echo
echo "Open this on your phone: ${URL}/d/34"
