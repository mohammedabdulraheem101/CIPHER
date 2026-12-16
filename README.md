# CIPHER — Experience-Driven AI Incident Response Agent

> **Remembers past outages, root causes, and which fixes worked or failed — turning organizational incident history into grounded, real-time response intelligence.**

![CIPHER Live Dashboard Motion Preview](docs/cipher-dashboard-motion.svg)

CIPHER is an experience-driven AI incident response and organizational memory platform built with **FastAPI**, **SQLite**, **Hindsight Cloud** (persistent semantic/temporal memory), and dual-provider LLM reasoning (**FreeLLMAPI + quota-aware Groq fallback** using `openai/gpt-oss-120b` and `qwen/qwen3.8-27b`). Instead of diagnosing outages from scratch or hallucinating generic playbooks, CIPHER retains incidents, autonomous investigations, and outcome feedback in Hindsight Cloud, deduplicates and curates relevant past outages when a new incident hits, proves memory value with **Before vs. After (Memory OFF vs. ON)** comparisons, and flags temporary/risky workarounds requiring engineer approval.

- **Walkthrough Demo Video:** [`docs/cipher-demo.mp4`](docs/cipher-demo.mp4) (1080p narrated overview of CIPHER's Hindsight memory loop, autonomous agent, and live dashboard)

> **Honest Learning & Verification Model:** CIPHER learns via persistent Hindsight Cloud `retain` and `recall` memory operations paired with strict evidence curation and post-LLM sanitization — never by modifying model weights or fabricating missing memories. Reported verification claims remain unverified unless backed by an explicit server attestation.

---

## Animated Incident Learning Loop

![CIPHER Incident Response Flow](docs/incident-response-flow.svg)

1. **Intake & Retain (`POST /api/incidents`)** — Engineers declare an outage (service, severity, description, error logs) or seed realistic synthetic outages (`POST /api/demo/seed`). CIPHER persists records in **SQLite** (`data/incidents.db`) and retains them in the Hindsight memory bank (`HINDSIGHT_BANK_ID`).
2. **Recall & Curate (`POST /api/incidents/{id}/investigate` & `backend/memory.py`)** — CIPHER queries Hindsight Cloud for similar historical outages, deduplicates repeated claims, and classifies retrieved evidence (`verified_root_cause`, `successful_fix`, `failed_fix`, `partial_fix`, `risky_temporary_mitigation`, `hypothesis`, `unverified_observation`).
3. **Autonomous Agent & Tool-Using Copilot (`backend/agent.py`, `backend/assistant.py`)** — Schema-validated function-calling loops inspect logs, query SQLite incidents, run Hindsight recall, detect proactive risks, and recover safely from malformed tool names/arguments or model quota limits.
4. **Verify, Compare & Learn (`POST /api/incidents/{id}/feedback`, `POST /api/incidents/{id}/evaluate`)** — Compare **Memory OFF (generic baseline)** vs. **Hindsight Memory ON (grounded historical citations)** side-by-side in the **Incident Drawer** or **Memory & Graph** view, then record `worked`, `failed`, or `partial` outcomes back into Hindsight Cloud so future outages benefit immediately.

---

## Evidence Curation & Confidence Calibration

![CIPHER Evidence Curation and Confidence Calibration](docs/cipher-learning-loop.svg)

Raw vector recall can surface duplicate observations, speculative guesses, failed remediation attempts, or risky manual hotfixes. CIPHER's curation pipeline (`backend/memory.py` + `backend/llm.py`) enforces strict guardrails before and after inference:

- **Deduplication by Incident & Evidence Class (`_curate_recall_results`):** Drops repeated Hindsight facts for the same claim so repetition never inflates confidence.
- **Negative Signal Preservation:** Failed fixes (`outcome: "failed"`) are explicitly preserved as `failed_fix` / `historical_failed` warnings so the agent avoids repeating broken fixes (such as scaling a database when the issue is a connection pool leak).
- **Risky Temporary Mitigation Guardrails:** Workaround/rollback/hotfix/manual-restart fixes or `partial` outcomes are labeled `risky_temporary_mitigation` with `requires_engineer_approval: true`.
- **Calibrated Confidence & Hallucination Stripping (`_sanitize_recommendation`):** Strips unretrieved `INC-*` IDs, caps unverified/hypothesis evidence below `high`, and requires distinct corroborating incidents before escalating confidence.
- **Function-Calling Resilience & Honest Errors:** `backend/agent.py` and `backend/assistant.py` validate tool names, schemas, argument types, and call IDs, rejecting unregistered tool calls without partial execution and returning real HTTP `502`/`503` details instead of fake fallbacks.

---

## Complete Capability Overview

| Surface | Implemented Capabilities | Code / Route |
|---|---|---|
| **Updated UI/UX (`main` + `UI/UX` branches)** | Light-canvas architectural dashboard + floating dark-charcoal cards, window layout toggles, live UTC clock, real-time SQLite KPI & MTTR cards, 1-click **Load Demo Data** onboarding, live queue filters (`All` / `Critical` / `Open`), `+ Declare Incident` modal, `⌘K` command palette, interactive `Workmind Copilot`, and bottom command bar (plus legacy `/legacy` UI). | [`index.html`](index.html), [`app.js`](app.js), [`reference-theme.css`](reference-theme.css), [`reference-final.css`](reference-final.css), [`drawer.css`](drawer.css), [`command.css`](command.css), [`frontend/`](frontend/) |
| **Autonomous Investigation Agent** | Multi-step read-only investigation loop (`get_incident`, `list_service_incidents`, `inspect_error_logs`, `recall_similar_incidents`) with full tool execution trace and provider/model attribution. | `POST /api/agent/incidents/{incident_id}/run` ([`backend/agent.py`](backend/agent.py)) |
| **Multi-Turn AI Copilot** | Tool-using organizational assistant (`get_platform_overview`, `list_incidents`, `get_incident_detail`, `search_knowledge`, `list_meetings`, `list_projects`, `get_proactive_signals`, `recall_organizational_memory`, `run_incident_investigation`) with conversation history. | `POST /api/assistant/chat` ([`backend/assistant.py`](backend/assistant.py)) |
| **Before / After Memory Proof & Learning Curve** | Interactive side-by-side **Memory OFF vs. Hindsight Memory ON** evaluation (`comparison_notes`) plus live Hindsight readiness, memory-guided run count, worked/failed fix ratios, and resolution metrics. | `POST /api/incidents/{incident_id}/evaluate`, `Memory & Graph` & `Analytics` views |
| **Outcome Learning Loop** | Record `worked`, `failed`, or `partial` engineer feedback with root cause, fix applied, and steps, retaining the learning signal in Hindsight Cloud. | `POST /api/incidents/{incident_id}/feedback` |
| **Organizational Knowledge, Meetings & Projects** | Capture deduplicated runbooks/decisions/lessons, extract structured meeting decisions/action items, track project blockers, and query Hindsight memory across all records. | `/api/knowledge*`, `/api/meetings*`, `/api/projects*` |
| **Proactive Signals & SQLite Persistence** | Thread-safe SQLite store (`data/incidents.db`) with legacy JSON migration, recurring-service detection, blocker alerts, MTTR analytics, and idempotent synthetic demo seeding. | [`backend/db.py`](backend/db.py), [`backend/store.py`](backend/store.py), [`backend/migrate.py`](backend/migrate.py), [`backend/seed_data.py`](backend/seed_data.py) |

### Current Scope & Honest Boundaries

- **Advisory Remediation (Human-in-the-Loop):** CIPHER diagnoses outages, cites historical incidents, and surfaces verified fixes vs. flagged warnings — engineers execute infrastructure changes and record outcomes back into CIPHER.
- **Manual / API Intake (No External Webhooks Yet):** Slack, Jira, GitHub, PagerDuty webhooks, and multi-tenant auth/RBAC are outside local demo scope (see [`docs/implementation-registry.md`](docs/implementation-registry.md)).
- **Python 3.10+ for Live Hindsight SDK:** `hindsight-client==0.4.18` requires Python 3.10+ (tested on Python 3.11).

---

## Architecture

```text
┌──────────────────────────────────────────────────────────────────────┐
│  CIPHER Dashboard UI (served at / via FastAPI)                       │
│  - index.html + app.js (Overview, Drawer, A/B Proof, Copilot, ⌘K)    │
│  - Legacy multi-tab UI preserved at /legacy (frontend/)              │
└───────────────────────────────────┬──────────────────────────────────┘
                                    │ HTTP / JSON (/api/*)
┌───────────────────────────────────▼──────────────────────────────────┐
│  FastAPI Backend (backend/main.py)                                   │
│  - Pydantic v2 schemas (backend/models.py)                           │
│  - SQLite store & JSON migration (backend/db.py, store.py, migrate)  │
│  - Evidence curation & deduplication (backend/memory.py)             │
│  - Autonomous agent & Copilot tool loops (agent.py, assistant.py)    │
│  - FreeLLMAPI + Groq quota-aware fallback (backend/llm.py)           │
└───────────────────┬───────────────────────────────┬──────────────────┘
                    │ retain / recall / reflect     │ chat / tool calls
                    ▼                               ▼
┌───────────────────────────────┐  ┌───────────────────────────────────┐
│  Hindsight Cloud              │  │  FreeLLMAPI & Groq API            │
│  (HINDSIGHT_BANK_ID)          │  │  (openai/gpt-oss-120b +           │
│                               │  │   qwen/qwen3.8-27b fallback)      │
└───────────────────────────────┘  └───────────────────────────────────┘
```

---

## Project Structure

```text
CIPHER/
├── backend/
│   ├── config.py                # Loads .env configuration (Hindsight, FreeLLMAPI, Groq, SQLite)
│   ├── db.py                    # SQLite connection, schema & serialization helpers
│   ├── store.py                 # Thread-safe IncidentStore + MTTR & learning analytics
│   ├── migrate.py               # Legacy incidents.json -> SQLite migration helper
│   ├── models.py                # Pydantic v2 request/response schemas
│   ├── memory.py                # Hindsight Cloud retain/recall/reflect + curation engine
│   ├── llm.py                   # FreeLLMAPI + quota-aware Groq client + JSON sanitizer
│   ├── agent.py                 # Autonomous read-only multi-step investigation agent
│   ├── assistant.py             # Multi-turn tool-using CIPHER AI Copilot
│   ├── main.py                  # FastAPI API routes & static UI serving
│   └── seed_data.py             # 4 idempotent synthetic demo outages (worked + failed signals)
├── frontend/                    # Legacy /legacy dashboard UI
├── docs/
│   ├── cipher-dashboard-motion.svg
│   ├── incident-response-flow.svg
│   ├── cipher-learning-loop.svg
│   ├── cipher-demo.mp4          # Narrated 1080p walkthrough video
│   └── implementation-registry.md
├── tests/
│   ├── test_agent.py
│   ├── test_api.py
│   ├── test_assistant_pipeline.py
│   ├── test_groq_fallback.py
│   ├── test_llm.py
│   ├── test_memory_curation.py
│   ├── test_platform_workflows.py
│   ├── test_sqlite_migration.py
│   ├── test_store.py
│   └── test_synthetic_paymentmapper_demo.py
├── scripts/
│   └── start_backend.sh         # Validated .venv Uvicorn launcher
├── index.html                   # Primary CIPHER Incident Command UI
├── app.js                       # Live FastAPI wiring, Copilot, A/B Proof & modules
├── styles.css
├── reference-theme.css
├── reference-final.css
├── drawer.css
├── command.css
├── requirements.txt
└── .env.example
```

---

## Quick Start

### 1. Create a Virtual Environment & Install Dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 2. Configure Environment Variables

Copy `.env.example` to `.env` and fill in your API keys:

```bash
cp .env.example .env
```

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `HINDSIGHT_API_URL` | Yes | `https://api.hindsight.vectorize.io` | Hindsight Cloud base URL |
| `HINDSIGHT_API_KEY` | Yes | — | Hindsight Cloud API key |
| `HINDSIGHT_BANK_ID` | Yes | `cipher-incidents` | Memory bank identifier |
| `FREELLMAPI_API_KEY` | Optional | — | Primary OpenAI-compatible FreeLLMAPI key |
| `FREELLMAPI_BASE_URL` | Optional | `http://127.0.0.1:31415/v1` | FreeLLMAPI endpoint URL |
| `FREELLMAPI_MODEL` | Optional | `openai/gpt-oss-120b` | FreeLLMAPI chat model |
| `GROQ_API_KEY` | Yes (or FreeLLMAPI) | — | Groq API key |
| `GROQ_PRIMARY_MODEL` | No | `openai/gpt-oss-120b` | Primary Groq model |
| `GROQ_FALLBACK_MODEL` | No | `qwen/qwen3.8-27b` | Quota-exhaustion fallback Groq model |
| `CIPHER_DATA_FILE` | No | `data/incidents.db` | Local SQLite database path |

### 3. Run the Server

```bash
./scripts/start_backend.sh
```

*(Or specify a custom port, e.g. `PORT=8001 ./scripts/start_backend.sh`.)*

- **Primary CIPHER UI:** `http://127.0.0.1:8000/`
- **Legacy Multi-Tab UI:** `http://127.0.0.1:8000/legacy`
- **API Reference (ReDoc):** `http://127.0.0.1:8000/redoc`

---

## Running Tests

```bash
.venv/bin/pytest -q
```

Verified suite: **147 tests passing** across all 10 test modules in `tests/` (SQLite persistence & migration, memory curation, confidence calibration, LLM fallback & function-calling validation, autonomous agent, assistant pipeline, API workflows, and UI serving).

---

## Troubleshooting

- **Hindsight returns `503`:** Confirm `HINDSIGHT_API_URL`, `HINDSIGHT_API_KEY`, network connectivity, and Python 3.10+.
- **LLM returns `503`:** Verify `GROQ_API_KEY` / `FREELLMAPI_API_KEY` in `.env`, ensure `GROQ_PRIMARY_MODEL` / `GROQ_FALLBACK_MODEL` (`qwen/qwen3.8-27b`) are active on your account, and restart the backend after updating `.env`.
- **Static `file://` vs. FastAPI:** Always launch via `./scripts/start_backend.sh` or `uvicorn backend.main:app` so `/api/*` requests reach FastAPI cleanly.
