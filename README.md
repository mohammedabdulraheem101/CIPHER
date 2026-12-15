# CIPHER

**Experience-Driven AI Incident Intelligence Agent**
*Hack With Hyderabad 4.4*

CIPHER is a working incident investigation system that learns from previous incident experience. It stores incident reports and verified outcomes in **Hindsight Cloud**, retrieves relevant past incidents for new cases, and uses **Groq** to generate evidence-grounded recommendations. When engineers verify whether a fix worked or failed, CIPHER retains that outcome so future investigations improve.

> CIPHER does **not** claim the LLM retrains itself. Learning happens through real memory operations (retain/recall) in Hindsight Cloud.

---

## What CIPHER Demonstrates

**Learning loop (end-to-end):**

1. A previous incident is stored (incident + logs + context) in Hindsight.
2. Engineers record the verified outcome (worked/failed/partial) and CIPHER retains it.
3. A new similar incident is submitted.
4. CIPHER recalls relevant past experiences from Hindsight (real API call).
5. Groq analyzes the current incident *with retrieved evidence* and cites historical incident IDs.
6. The engineer verifies the fix outcome and records feedback.
7. Future investigations benefit from the stored experience.

---

## Features

- **Incident submission:** title, description, affected service, severity, error logs.
- **Real Hindsight memory:** retain incident reports and resolution feedback; recall relevant memories.
- **AI investigation (Groq):** likely root causes, investigation steps, and recommended fixes.
- **Evidence-grounded output:** recommendations cite retrieved incident IDs when evidence exists.
- **Evidence curation:** raw Hindsight recall is deduplicated and classified (verified root cause, successful/failed/partial fix, risky temporary mitigation, hypothesis, unverified observation) before prompting.
- **Confidence calibration:** repeated or unverified memories cannot inflate confidence to high; failed fixes and risky mitigations are flagged explicitly.
- **Memory on/off evaluation:** compare investigation with Hindsight memory enabled vs disabled.
- **Resolution feedback:** record worked/failed/partial outcomes and retain them.
- **Analytics dashboard:** incident counts, recurring root causes, fix outcome stats.
- **Safety/clarity:** synthetic demo data labeled, API failures surfaced clearly, no fake memory results.

---

## Architecture

```text
┌──────────────────────────────┐
│  Frontend (HTML/CSS/JS)      │
│  - Incident form             │
│  - Investigation view        │
│  - Memory evidence panel     │
│  - Feedback + analytics      │
└──────────────┬───────────────┘
               │ HTTP (JSON)
┌──────────────▼───────────────┐
│  FastAPI Backend             │
│  - Validation (Pydantic)     │
│  - Orchestration             │
│  - Local incident store      │
└───────┬───────────────┬──────┘
        │               │
        │ retain/recall │ chat completion
        ▼               ▼
┌────────────────┐  ┌──────────────────┐
│ Hindsight Cloud│  │ Groq API         │
│ (memory bank)  │  │ (reasoning LLM)  │
└────────────────┘  └──────────────────┘
```

### Why Hindsight is central
- **Retain:** incidents and verified feedback are written to a dedicated Hindsight bank (`HINDSIGHT_BANK_ID`).
- **Recall:** new investigations query Hindsight for similar past incidents/outcomes.
- **Grounding:** Groq receives the current incident + retrieved memories and is instructed to cite only retrieved incident IDs.
- **Curation after recall:** Hindsight results are deduplicated by incident/claim, verified feedback is prioritized, and distinct incident IDs are preserved before Groq sees the evidence.
- **No fake memory:** if Hindsight recall fails when memory is enabled, the API returns an error (503) instead of pretending.

### Local store
`data/incidents.json` stores incidents, investigations, and feedback for the UI/history/analytics. Hindsight is the memory system used for retrieval/learning.

---

## Project Structure

```text
CIPHER/
  backend/
    main.py          # FastAPI app + API routes + static frontend serving
    config.py        # Environment/config loading
    models.py        # Pydantic request/response models
    memory.py        # Real Hindsight Cloud integration (retain/recall/reflect)
    llm.py           # Groq reasoning + evidence-grounding/sanitization
    store.py         # Local JSON incident store
    seed_data.py     # Synthetic demo incidents/outcomes
  frontend/
    index.html       # Dashboard UI
    styles.css       # Styling
    app.js           # API wiring + UI state/rendering
  tests/
    test_api.py      # API/workflow tests (mocked external services)
    test_store.py    # Local store tests
    test_llm.py      # Grounding/sanitization tests
    test_memory_curation.py # Dedup + evidence-class/confidence tests
  .env.example
  requirements.txt
  README.md
```

---

## Requirements

- Windows (PowerShell instructions below) / macOS / Linux
- Python 3.11+ (tested with Python 3.12)
- Hindsight Cloud API key (for real memory)
- Groq API key (for real reasoning)

---

## Setup (Windows PowerShell)

### 1. Clone / open the project
```powershell
cd C:\path\to\CIPHER
```

### 2. Create and activate a virtual environment
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks activation:
```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

### 3. Install dependencies
```powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### 4. Configure environment variables
Copy the example file and fill in **your local** values:

```powershell
Copy-Item .env.example .env
```

Edit `.env` (do not commit it). Required variables are listed below.

### 5. Run the app
```powershell
python -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
```

Open: http://127.0.0.1:8000

---

## Environment Variables (`.env`)

These are the **exact variable names** expected by the app (see `.env.example`):

| Variable | Required | Purpose |
|---|---:|---|
| `HINDSIGHT_API_URL` | Yes (for live memory) | Hindsight Cloud base URL (default: `https://api.hindsight.vectorize.io`) |
| `HINDSIGHT_API_KEY` | Yes (for live memory) | Hindsight Cloud API key (keep secret) |
| `HINDSIGHT_BANK_ID` | Yes | Memory bank ID for CIPHER (default: `cipher-incidents`) |
| `GROQ_API_KEY` | Yes (for live reasoning) | Groq API key (keep secret) |
| `GROQ_MODEL` | Yes | Groq model ID (default: `llama-3.3-70b-versatile`; verify availability in your Groq account) |
| `APP_ENV` | No | App environment label (default: `development`) |
| `LOG_LEVEL` | No | Logging level (default: `INFO`) |
| `CIPHER_DATA_FILE` | No | Local JSON store path (default: `data/incidents.json`) |

**Security notes:**
- Never commit `.env`.
- Never put API keys in frontend code.
- Never paste secrets into issue trackers or chat logs.

---

## API Endpoints

Base URL: `http://127.0.0.1:8000`

### Health
- `GET /api/health` — basic config status (no live external calls beyond config presence).
- `GET /api/health/hindsight` — **real** Hindsight connectivity check (ensures bank + probe recall). Returns 503 with real error on failure.
- `GET /api/health/groq` — **real** Groq connectivity/model check. Returns 503 with real error on failure.

### Incidents
- `POST /api/incidents` — create incident, save locally, retain in Hindsight.
- `GET /api/incidents` — list incidents (newest first).
- `GET /api/incidents/{incident_id}` — get one incident.

### Investigation
- `POST /api/incidents/{incident_id}/investigate` — run investigation.
  - body: `{ "use_memory": true|false, "budget": "low|mid|high", "max_tokens": 2048 }`
  - when `use_memory=true`: performs **real Hindsight recall** then Groq analysis.
  - when `use_memory=false`: skips recall (comparison mode).

- `POST /api/incidents/{incident_id}/evaluate` — A/B evaluation (memory-enabled real recall + memory-disabled run).

### Feedback / learning
- `POST /api/incidents/{incident_id}/feedback` — record verified outcome and retain feedback in Hindsight.
  - body: `{ "outcome": "worked|failed|partial", "root_cause": "...", "fix_applied": "...", "investigation_steps": "...", "notes": "...", "investigation_id": "INV-..." }`

### Analytics / demo
- `GET /api/analytics` — aggregate stats and incident list.
- `POST /api/demo/seed` — seeds **synthetic** demo incidents and retains them in Hindsight (real retain calls). Fails clearly if Hindsight is not configured.

---

## Running Tests

### Automated tests (no live external APIs)
The pytest suite uses mocked Hindsight/Groq services and a temp local store.

```powershell
python -m pytest -q
```

What is covered:
- Local store create/get/feedback/analytics (`tests/test_store.py`)
- LLM grounding sanitization (no invented incident IDs; memory-disabled labeling) (`tests/test_llm.py`)
- Evidence curation and confidence calibration (dedup, verified vs unverified, failed/risky fixes) (`tests/test_memory_curation.py`)
- API contracts/workflow with mocked services (`tests/test_api.py`):
  - create incident retains to Hindsight (mocked)
  - investigate with memory uses recall + analysis
  - investigate without memory skips recall
  - recall failure returns 503 (no fake fallback)
  - feedback retains and resolves incident
  - evaluation runs both modes
  - payload validation errors

### Live smoke test (requires real keys in `.env`)
This is **not** faked. Only run after setting real env vars locally.

```powershell
# 1) Start server
python -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000

# 2) In another terminal (with venv active):
# Check real connectivity (will return real errors if misconfigured)
Invoke-RestMethod http://127.0.0.1:8000/api/health
Invoke-RestMethod http://127.0.0.1:8000/api/health/hindsight
Invoke-RestMethod http://127.0.0.1:8000/api/health/groq
```

Optional API smoke flow (PowerShell):
```powershell
$body = @{
  title="Checkout API returning 500 after deployment"
  description="After deploy, checkout fails with 500"
  affected_service="checkout-service"
  severity="critical"
  error_logs="NullPointerException paymentMethod is null"
  synthetic=$true
} | ConvertTo-Json
$created = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/incidents -ContentType 'application/json' -Body $body
$created

$inv = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/incidents/$($created.incident.incident_id)/investigate" -ContentType 'application/json' -Body '{"use_memory":true,"budget":"mid","max_tokens":2048}'
$inv.investigation.recalled_memories | Select-Object incident_id,score,record_type,outcome
```

---

## Hackathon Demo Script (recommended)

Use synthetic data (clearly labeled) for a reliable demo.

1. **Start server** and open the dashboard.
2. **Confirm health panel** shows Hindsight + Groq connected (real checks).
3. Click **Seed demo data** (creates synthetic incidents and retains them in Hindsight).
4. Go to **New Incident** and submit a similar incident, e.g.:
   - Service: `checkout-service`
   - Title: `Checkout 500 for saved cards after provider schema change`
   - Logs include `NullPointerException paymentMethod is null`
   - Mark as synthetic.
5. Go to **Investigate**:
   - Run **A/B evaluation**.
   - Show **Memory-disabled** run: no historical IDs / more generic.
   - Show **Memory-enabled** run: retrieved Hindsight memories and cited incident IDs (evidence panel).
6. Submit **Resolution feedback** (worked/failed) and retain it.
7. Submit another similar incident and investigate again — show the new outcome influences recommendations.

**What to point out to judges:** the evidence panel shows actual recalled memories (with incident IDs/scores) returned by Hindsight; the AI cites those IDs; feedback is retained.

---

## Troubleshooting

- **Hindsight health check fails (503):** verify `HINDSIGHT_API_URL` and `HINDSIGHT_API_KEY` in `.env`, network access, and that the key has access to the bank. The status pill reports only the live check result; `/api/health` reports configuration presence and does not claim connectivity by itself.
- **Groq health check fails (503):** verify `GROQ_API_KEY` and that `GROQ_MODEL` is available in your Groq account.
- **`uvicorn` not found:** ensure venv is activated, or run `python -m uvicorn ...`.
- **Port already in use:** change port (`--port 8001`) and open that URL.
- **CORS/frontend issues:** frontend is served by FastAPI at `/` (recommended). Opening `index.html` directly may not work as expected.
- **Seed demo fails:** Hindsight must be configured; the endpoint returns real errors (no fake success).

---

## Known Limitations

- Local JSON store is simple (single-node/demo); not a production database.
- No authentication/authorization (hackathon scope).
- Hindsight recall quality depends on stored data volume/quality and query formulation.
- LLM outputs are advisory; human verification is required before marking fixes as worked.
- Automated tests mock external services; live Hindsight/Groq behavior must be validated with real credentials.

---

## License / Notes

Built for Hack With Hyderabad 4.4. Demo incidents are synthetic and labeled as such. Do not store real secrets or sensitive production logs in demo data.
