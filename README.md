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
| `/rep?key=...` | Sales rep | Help requests with a short brief of the shopper |
| `/manager?key=...` | Manager | Visits, reservations, cost, and why shoppers left |

The deploy script prints the staff key.

## Layout

- `app/agent.py` the voice agent and its instruction
- `app/store/` mock store, offer maths, grid routing, tools
- `app/fast_api_app.py`, `app/live.py` web server and live event mapping
- `app/backoffice.py` rep, manager and QR pages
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
bash scripts/setup_knowledge.sh YOUR_PROJECT_ID     # data store, then deploy.sh again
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
