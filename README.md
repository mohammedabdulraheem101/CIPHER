# CIPHER — Experience-Driven AI Incident Response Agent

> **Remembers past outages, verified root causes, and which fixes worked or failed — turning organizational incident history into grounded, real-time response intelligence.**

![CIPHER Live Dashboard Motion Preview](docs/cipher-dashboard-motion.svg)

CIPHER is an experience-driven AI incident response and organizational memory platform built with **FastAPI**, **Hindsight Cloud** (persistent semantic/temporal memory), and **Groq** (evidence-grounded LLM reasoning). Instead of treating every outage from scratch or hallucinating generic playbooks, CIPHER retains every incident, investigation, and engineer-verified outcome in Hindsight Cloud, retrieves and curates relevant past outages when a new incident strikes, and tells responders **why** a fix worked, **which fixes failed**, and **which temporary mitigations require engineer approval**.

> **Honest Learning Model:** CIPHER does **not** claim that the LLM retrains its weights. Learning happens through real `retain` and `recall` memory operations in **Hindsight Cloud** paired with strict evidence curation and post-LLM sanitization.

---

## Animated Incident Learning Loop

![CIPHER Incident Response Flow](docs/incident-response-flow.svg)

1. **Intake & Retain (`POST /api/incidents`)** — Engineers declare an outage (service, severity, description, error logs). CIPHER persists it locally in `data/incidents.json` and retains it in the Hindsight memory bank (`HINDSIGHT_BANK_ID`).
2. **Recall & Curate (`POST /api/incidents/{id}/investigate`)** — CIPHER queries Hindsight Cloud for similar historical outages, deduplicates repeated facts, and classifies every retrieved memory (`verified_root_cause`, `successful_fix`, `failed_fix`, `partial_fix`, `risky_temporary_mitigation`, `hypothesis`, `unverified_observation`).
3. **Grounded Groq Reasoning (`backend/llm.py`)** — Groq analyzes the outage using **only** curated retrieved evidence, cites exact `INC-*` IDs, surfaces `evidence_gaps` and `warnings`, and enforces confidence ceilings so unverified hypotheses never masquerade as verified fixes.
4. **Verify & Learn (`POST /api/incidents/{id}/feedback`)** — Once engineers apply a real-world fix, they record whether the outcome `worked`, `failed`, or was `partial`, along with the verified root cause and fix applied. CIPHER retains this verification back into Hindsight Cloud so every future outage benefits.

---

## Evidence Curation & Confidence Calibration

![CIPHER Evidence Curation and Confidence Calibration](docs/cipher-learning-loop.svg)

Raw vector/semantic recall can surface duplicate facts, speculative observations, failed remediation attempts, or risky manual hotfixes. CIPHER's curation pipeline (`backend/memory.py` + `backend/llm.py`) enforces guardrails before and after LLM inference:

- **Deduplication by Incident & Evidence Class (`_curate_recall_results`)**: Drops repeated Hindsight facts for the same claim so repetition never inflates confidence.
- **Negative Signal Preservation**: Failed fixes (`outcome: "failed"`) are explicitly labeled `failed_fix` / `historical_failed` with warnings so the agent does **not** re-suggest broken fixes (for example, scaling the DB when the real issue was a connection pool leak).
- **Risky Temporary Mitigation Guardrails**: Fixes containing workaround/rollback/hotfix/manual-restart terminology or `partial` outcomes are tagged `risky_temporary_mitigation` with `requires_engineer_approval: true`.
- **Calibrated Confidence Ceilings (`_sanitize_recommendation`)**: Strips any hallucinated `INC-*` IDs not present in retrieved memories, caps hypothesis-only evidence at `low`/`medium`, and requires at least two distinct verified incidents for `high` confidence.
- **No Fake Fallbacks**: If Hindsight recall or Groq fails when requested, the API returns HTTP `503` with real error details instead of fabricating memories.

---

## Complete Capability Overview

| Surface | Implemented Capabilities | Code / Route |
|---|---|---|
| **Incident Command UI** | Light-canvas architectural dashboard with floating dark-charcoal sidebar, 4 signal cards, live incident queue (`All` / `Critical` / `Open` filters), incident detail drawer (`Investigate`, `A/B Evaluate`, `Record Outcome`), `+ Declare Incident` modal, `⌘K` global command palette, `Workmind Copilot` briefing, and bottom `Codex` command bar. | [index.html](index.html), [app.js](app.js), [reference-theme.css](reference-theme.css), [reference-final.css](reference-final.css) |
| **Incident Memory & AI Investigation** | Retain incidents + error logs, recall curated past incidents, generate root causes, prioritized investigation steps, and evidence-typed fixes with memory ON/OFF A/B evaluation. | `POST /api/incidents`, `POST /api/incidents/{id}/investigate`, `POST /api/incidents/{id}/evaluate` |
| **Outcome Learning Loop** | Record `worked` / `failed` / `partial` engineer feedback, auto-resolve incidents on verified `worked` fixes, and retain learning signals in Hindsight Cloud. | `POST /api/incidents/{id}/feedback` |
| **Organizational Knowledge & Copilot** | Capture deduplicated runbooks/decisions/lessons and ask memory-grounded questions with source citations and uncertainties. | `POST/GET /api/knowledge`, `POST /api/knowledge/ask` |
| **Meeting Intelligence** | Store meeting notes/transcripts, extract summaries, decisions, risks, and action items with Groq, and retain to Hindsight. | `POST/GET /api/meetings`, `POST /api/meetings/{id}/analyze` |
| **Project Intelligence** | Track projects, milestones, decisions, and blockers; retain updates to Hindsight; answer project status questions from records + recall. | `POST/GET /api/projects`, `POST /api/projects/{id}/updates`, `POST /api/projects/{id}/ask` |
| **Proactive Signals & Analytics** | Detect recurring service outages, repeated verified root causes, unresolved meeting action items, and blocked projects; aggregate resolution & outcome analytics. | `GET /api/proactive`, `GET /api/analytics`, `GET /api/summary` |
| **Idempotent Synthetic Seeding** | Seed 4 realistic synthetic outages (`checkout-service` NPE, saved-card schema change, `auth-service` HikariPool exhaustion with a negative failed-fix signal, `email-worker` backlog) with stable `demo_key` deduplication. | `POST /api/demo/seed` ([backend/seed_data.py](backend/seed_data.py)) |

### Current Scope & Honest Boundaries

- **Advisory Remediation (Human-in-the-Loop):** CIPHER diagnoses outages, cites past incidents, and recommends verified fixes or flagged temporary mitigations—engineers execute changes in production and record the outcome back into CIPHER. It does not autonomously run infrastructure commands or merge code.
- **Manual / API Intake (No External Connectors Yet):** As tracked in [docs/implementation-registry.md](docs/implementation-registry.md), Slack, Jira, GitHub, PagerDuty, monitoring webhooks, and authentication/RBAC are not implemented.
- **Python Version for Live Hindsight SDK:** `hindsight-client==0.4.18` requires **Python 3.10+**. When running on Python 3.9, `backend/memory.py` gracefully defers the import so the FastAPI app, local JSON store, and mocked pytest suite run cleanly, and surfaces a clear runtime message if live Hindsight calls are invoked without the SDK.

---

## Architecture

```text
┌─────────────────────────────────────────────────────────────────┐
│  CIPHER Dashboard UI (served at / via FastAPI)                  │
│  - index.html + app.js (Overview, Drawer, Declare Modal, ⌘K)    │
│  - Legacy dashboard preserved at /legacy (frontend/)            │
└───────────────────────────────┬─────────────────────────────────┘
                                │ HTTP / JSON (/api/*)
┌───────────────────────────────▼─────────────────────────────────┐
│  FastAPI Backend (backend/main.py)                              │
│  - Request/response validation (Pydantic v2: backend/models.py) │
│  - Local JSON persistence (data/incidents.json: store.py)       │
│  - Evidence curation & deduplication (backend/memory.py)        │
│  - Prompt grounding & output sanitization (backend/llm.py)      │
└──────────────┬────────────────────────────────┬─────────────────┘
               │ retain / recall / reflect      │ chat completions
               ▼                                ▼
┌──────────────────────────────┐  ┌───────────────────────────────┐
│  Hindsight Cloud             │  │  Groq API                     │
│  (HINDSIGHT_BANK_ID)         │  │  (GROQ_MODEL)                 │
└──────────────────────────────┘  └───────────────────────────────┘
```

---

## Project Structure

```text
CIPHER/
├── backend/
│   ├── __init__.py
│   ├── config.py                # Loads .env configuration via python-dotenv
│   ├── main.py                  # FastAPI routes, API endpoints, static UI serving
│   ├── models.py                # Pydantic schemas for incidents, feedback, knowledge, meetings, projects
│   ├── memory.py                # Hindsight Cloud retain/recall/reflect + evidence curation engine
│   ├── llm.py                   # Groq reasoning prompts + strict JSON sanitization & calibration
│   ├── store.py                 # Thread-safe local JSON persistence & analytics aggregation
│   └── seed_data.py             # Synthetic demo outages with worked & failed feedback records
├── frontend/                    # Original /legacy multi-view dashboard UI
├── docs/
│   ├── cipher-dashboard-motion.svg
│   ├── incident-response-flow.svg
│   ├── cipher-learning-loop.svg
│   └── implementation-registry.md
├── tests/
│   ├── test_api.py              # FastAPI contract, seeding, UI serving & workflow tests
│   ├── test_llm.py              # Grounding sanitizer & ID-filtering tests
│   ├── test_memory_curation.py  # Deduplication, evidence-class & confidence calibration tests
│   ├── test_platform_workflows.py # Knowledge, meetings, projects & proactive intelligence tests
│   └── test_store.py            # Local JSON store & analytics tests
├── index.html                   # Primary CIPHER Incident Command UI/UX
├── app.js                       # Interactive dashboard + FastAPI API wiring
├── styles.css                   # Base layout primitives
├── reference-theme.css          # Light-canvas & dark-charcoal card design system
├── reference-final.css          # Geometric backdrop, 3D C emblem, window controls & command bar
├── drawer.css                   # Incident detail drawer, modal forms & module views
├── command.css                  # Global search (⌘K) command palette
├── requirements.txt
└── .env.example
```

---

## Quick Start

### 1. Create a Virtual Environment & Install Dependencies

**macOS / Linux (`zsh` / `bash`):**
```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

> **Note:** Use Python **3.10+** (recommended 3.11 or 3.12) if you are installing `hindsight-client==0.4.18` for live Hindsight Cloud calls.

### 2. Configure Environment Variables

Copy `.env.example` to `.env` and add your API keys:

```bash
cp .env.example .env
```

| Variable | Required for Live AI | Default | Purpose |
|---|---|---|---|
| `HINDSIGHT_API_URL` | Yes | `https://api.hindsight.vectorize.io` | Hindsight Cloud base URL |
| `HINDSIGHT_API_KEY` | Yes | — | Hindsight Cloud API key |
| `HINDSIGHT_BANK_ID` | Yes | `cipher-incidents` | Memory bank identifier |
| `GROQ_API_KEY` | Yes | — | Groq API key |
| `GROQ_MODEL` | Yes | `llama-3.3-70b-versatile` | Groq chat completion model |
| `APP_ENV` | No | `development` | Environment label |
| `LOG_LEVEL` | No | `INFO` | Python logging level |
| `CIPHER_DATA_FILE` | No | `data/incidents.json` | Local JSON store path |

### 3. Run the Server

```bash
uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
```

Or use the repository launcher, which validates that the selected Python
interpreter is executable before starting FastAPI:

```bash
./scripts/start_backend.sh
```

> **Important:** Do not use a static file preview server for CIPHER. It can
> render the dashboard, but `/api/*` requests will return 404 because the
> FastAPI backend is not running. If the launcher reports a broken `.venv`,
> recreate it with an installed Python 3.10+ interpreter and reinstall the
> dependencies.

- **Primary CIPHER UI/UX:** `http://127.0.0.1:8000/`
- **Legacy Multi-Tab UI:** `http://127.0.0.1:8000/legacy`
- **API Reference (ReDoc):** `http://127.0.0.1:8000/redoc`

---

## API Reference

### Health & Connectivity
- `GET /api/health` — Configuration status (Hindsight/Groq env presence, bank ID, model, data file).
- `GET /api/health/hindsight` — Live Hindsight Cloud bank & probe recall check (`503` on failure).
- `GET /api/health/groq` — Live Groq model availability check (`503` on failure).

### Incidents, Investigation & Learning
- `POST /api/incidents` — Create incident locally and retain in Hindsight Cloud.
- `GET /api/incidents` — List stored incidents (newest first).
- `GET /api/incidents/{incident_id}` — Fetch single incident with investigation and feedback history.
- `POST /api/incidents/{incident_id}/investigate` — Body: `{"use_memory": true, "budget": "mid", "max_tokens": 2048}`. Recalls curated Hindsight memories and generates grounded root causes, steps, and fixes with Groq.
- `POST /api/incidents/{incident_id}/evaluate` — Runs both memory-enabled and memory-disabled investigations side-by-side with `comparison_notes`.
- `POST /api/incidents/{incident_id}/feedback` — Body: `{"outcome": "worked|failed|partial", "root_cause": "...", "fix_applied": "...", "investigation_steps": "...", "notes": "..."}`. Saves feedback, resolves incident on `worked`, and retains the verified learning signal in Hindsight.

### Knowledge, Meetings, Projects & Proactive Signals
- `POST /api/knowledge` / `GET /api/knowledge` — Capture deduplicated organizational knowledge and retain in Hindsight.
- `POST /api/knowledge/ask` — Answer operational questions from Hindsight recall + Groq.
- `POST /api/meetings` / `GET /api/meetings` / `GET /api/meetings/{meeting_id}` / `POST /api/meetings/{meeting_id}/analyze` — Capture meeting notes, extract decisions/action items/risks with Groq, and optionally retain to Hindsight.
- `POST /api/projects` / `GET /api/projects` / `GET /api/projects/{project_id}` / `POST /api/projects/{project_id}/updates` / `POST /api/projects/{project_id}/ask` — Track project updates and answer memory-backed status questions.
- `GET /api/proactive` — Surface recurring incident services, repeated verified root causes, unresolved meeting actions, and blocked projects with source evidence.
- `GET /api/analytics` / `GET /api/summary` — Aggregate incident counts, recurring root causes, and `worked`/`failed`/`partial` fix stats.
- `POST /api/demo/seed` — Idempotently seeds 4 synthetic outages + outcomes into local store and Hindsight.

---

## Running Tests

The automated pytest suite verifies store persistence, evidence curation, confidence calibration, LLM sanitization, API workflows, and UI asset serving using mocked Hindsight/Groq clients (no live external API calls required):

```bash
pytest -v
```

Current suite: **29 tests passing** across `tests/test_api.py`, `tests/test_llm.py`, `tests/test_memory_curation.py`, `tests/test_platform_workflows.py`, and `tests/test_store.py`.

---

## Troubleshooting

- **Hindsight returns `503`:** Confirm `HINDSIGHT_API_URL`, `HINDSIGHT_API_KEY`, network connectivity, and that Python 3.10+ is used so `hindsight-client` is installed.
- **Groq returns `503`:** Verify `GROQ_API_KEY` and that `GROQ_MODEL` is enabled on your Groq account.
- **Static `file://` vs. FastAPI:** Always launch via `uvicorn backend.main:app` and open `http://127.0.0.1:8000/` so frontend API calls reach the FastAPI server.
