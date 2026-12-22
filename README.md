# Automotive Diagnostic & Service Advisor Assistant

A multi-turn automotive diagnostic CLI built with **Microsoft Foundry (Responses API)**, keyless **Microsoft Entra ID** authentication (`DefaultAzureCredential`), and custom Python function tools backed by a local **SQLite vehicle telemetry star schema**.

## Architecture
- **Orchestration:** Microsoft Foundry Responses API (`gpt-5-mini`) with server-side conversation state (`previous_response_id`).
- **Authentication:** Keyless `DefaultAzureCredential` via `AIProjectClient` (no hardcoded API keys).
- **Deterministic Tools (`diagnostic_tools.py`):**
  - `query_dtc_telemetry`: Joins `dim_dtc` and `fact_telemetry` in `vehicle_telemetry_dw.db` to retrieve historical DTC counts, anomaly rates, and sensor aggregates.
  - `get_vehicle_fault_history`: Joins `dim_vehicle` and `fact_telemetry` for vehicle-level fault summaries.
  - `estimate_repair`: Computes parts availability and labor cost estimates.
- **Observability:** Logs per-turn latency, invoked tools, and token usage to `session_telemetry.jsonl`.

## Quick Start
```bash
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Add your Microsoft Foundry Project Endpoint to .env
az login
python diagnostic_advisor.py