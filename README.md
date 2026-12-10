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
| Hosting | Cloud Run |

```
phone browser  <-- WebSocket audio -->  Cloud Run (FastAPI + ADK run_live)
                                          |-- Gemini 3.8 Live
                                          |-- Agent Platform Sessions
                                          `-- tools --> Firestore
```

Prices, offer and EMI maths and walking routes are computed in code
(`app/store/`), never by the model.

## Layout

- `app/agent.py` the voice agent and its instruction
- `app/store/` mock store, offer maths, grid routing, tools
- `app/fast_api_app.py`, `app/live.py` web server and live event mapping
- `app/static/` the shopper page
- `tests/` unit tests and the live loop with a faked Gemini connection

## Run

```bash
uv sync
uv run pytest
cp .env.example .env          # set your project id
gcloud auth application-default login
uv run python -m app.fast_api_app     # http://localhost:8000/d/34
```

## Deploy

```bash
bash scripts/deploy.sh YOUR_PROJECT_ID
```

If the first start fails:

```bash
STORE_BACKEND=memory bash scripts/deploy.sh YOUR_PROJECT_ID   # skip Firestore
LIVE_VOICE= bash scripts/deploy.sh YOUR_PROJECT_ID            # default voice
gcloud run services logs read salesassist --region us-central1 --limit 50
```

Phones need HTTPS for the microphone, so test on the Cloud Run link.
