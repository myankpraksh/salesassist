# SalesAssist

A voice sales expert at every display in a large electronics store. Shoppers
scan the QR code on a display and just talk, in Hinglish, Telugu or English.
The agent knows which product is in front of them, answers out loud, compares,
gives directions to another display, works out the price on each bank card,
reserves stock and calls a sales rep.

Prototype for the Build with Gemini hackathon (team unbuilt). All products,
prices, offers, stock and the store map are **mock data**.

## Built with

| Part | Google service |
|---|---|
| Live voice | Gemini 3.8 Live on Agent Platform |
| Agent and tools | Agent Development Kit (ADK), scaffolded with `agents-cli` |
| Conversation sessions | Agent Platform Sessions |
| Store data | Firestore |
| Spec sheets and offer terms | Agent Search data store in Gemini Enterprise |
| Staff agent | ADK text agent on Agent Runtime, registered in Gemini Enterprise |
| Store tools for other agents | MCP server (`/mcp/` on Cloud Run) |
| "Why they did not buy" summary | Gemini 3.8 Flash |
| Hosting | Cloud Run |

```
phone browser  <-- WebSocket audio -->  Cloud Run (FastAPI + ADK run_live)
                                          |-- Gemini 3.8 Live
                                          |-- Agent Platform Sessions
                                          `-- tools --> Firestore, data store
                                                          ^
Gemini Enterprise app --> staff agent on Agent Runtime ---'
                          (catalogue, stock, offers over MCP from Cloud Run)
```

Prices, offer and EMI maths and walking routes are computed in code
(`app/store/`), never by the model.

## Pages

| Page | For | What it does |
|---|---|---|
| `/d/34` (also 28, 12) | Shopper | Talk about the product on that display |
| `/qr` | Store | Printable QR codes, one per display |
| `/staff` | Rep and manager | The staff web app (sign in with Google), see below |

The deploy script prints the staff app link and the key the MCP server uses.

## Staff web app

`/staff` is one web app for reps and managers (`/rep` and `/manager` go there). People sign in
with Google. A **rep** sees help requests, products, stock and orders; a **manager** also gets
the dashboard (date ranges), visits, the written summary, displays, knowledge, the team and
the audit log. The role is read from the team list on every request, so removing someone
takes effect at once. Every change is written to the audit log.

Set up once:

1. In Google Cloud, APIs and Services, Credentials, create an OAuth client id of type
   Web application. Add the Cloud Run link (and `http://localhost:8000` for local runs) under
   Authorised JavaScript origins.
2. Deploy with the client id and the managers who are always allowed in (they cannot be
   removed in the app):

   ```bash
   GOOGLE_CLIENT_ID=xxxx.apps.googleusercontent.com BOOTSTRAP_MANAGERS=you@example.com,boss@example.com \
     bash scripts/deploy.sh YOUR_PROJECT_ID
   ```

   The script keeps the values already on the service, keeps `SESSION_SECRET` the same across
   deploys and prints `.../staff`. Managers then add reps in the Team page.
3. Locally, set `STAFF_DEV_EMAIL` in `.env` to skip Google sign-in (it is ignored on Cloud Run).

Settings: `GOOGLE_CLIENT_ID`, `SESSION_SECRET`, `BOOTSTRAP_MANAGERS`, `STORE_TZ` (date ranges
use this time zone, default Asia/Kolkata), `STAFF_DEV_EMAIL`. The staff agent asks a signed in
person for a one-time code (Connect assistant in the app).

## Layout

- `app/agent.py` the voice agent and its instruction
- `app/store/` mock store, offer maths, grid routing, tools
- `app/fast_api_app.py`, `app/live.py` web server and live event mapping
- `app/backoffice.py` the QR page and the MCP key check
- `app/auth.py`, `app/api/`, `app/services/` staff sign-in, REST routes and services
- `app/static/` the web pages
- `staff/` the staff agent for Gemini Enterprise (uses the same `app/store/`)
- `knowledge/` demo spec sheets and offer terms, written from the mock data
- `tests/` unit tests and the live loop with a faked Gemini connection

## Run

```bash
uv sync
uv run pytest
cp .env.example .env          # set your project id
gcloud auth application-default login
uv run python -m app.fast_api_app     # http://localhost:8000/d/34
```

On Windows, `powershell -ExecutionPolicy Bypass -File scripts\run_local.ps1`
does the sync and starts the server.

## Deploy

Run these in Cloud Shell, from this folder.

```bash
bash scripts/deploy.sh YOUR_PROJECT_ID              # shopper app on Cloud Run
bash scripts/setup_knowledge.sh YOUR_PROJECT_ID     # creates the data store
STORE_BACKEND=firestore uv run python scripts/sync_knowledge.py YOUR_PROJECT_ID   # loads the documents, then deploy.sh again
bash scripts/deploy_staff.sh YOUR_PROJECT_ID APP_ID # staff agent in Gemini Enterprise
```

`APP_ID` is the Gemini Enterprise app. Leave it out to deploy to Agent Runtime
only.

If the first start fails:

```bash
STORE_BACKEND=memory bash scripts/deploy.sh YOUR_PROJECT_ID   # skip Firestore
LIVE_VOICE= bash scripts/deploy.sh YOUR_PROJECT_ID            # default voice
gcloud run services logs read salesassist --region us-central1 --limit 50
```

Phones need HTTPS for the microphone, so test on the Cloud Run link.
