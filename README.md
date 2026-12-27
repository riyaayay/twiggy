# Twiggy Genie v1

Food-discovery and ordering system built with **FastAPI**, **SQLAlchemy 2.0**, a **Streamable HTTP MCP server** (`/mcp`), a code-gated **Genie agent loop** (`genie/`), a single-page **SSE Chat UI** (`/`), and an independent-oracle **eval harness** (`evals/`).

---

## 1. Setup

```powershell
# Python 3.11+ with the workspace virtualenv
d:\twiggy\.venv\Scripts\python.exe -m pip install -r requirements.txt  # if setting up a fresh env
```

Start the FastAPI + MCP + Chat UI server (auto-seeds `twiggy_genie_v1/` into SQLite on startup, or Postgres via `DATABASE_URL`):

```powershell
d:\twiggy\.venv\Scripts\uvicorn.exe commerce.app:create_app --factory --host 127.0.0.1 --port 8000
```

- Single-page Chat UI: `http://127.0.0.1:8000/`
- Remote MCP endpoint: `http://127.0.0.1:8000/mcp`
- Optional environment variables (see [.env.example](file:///d:/twiggy/.env.example)):
  - `DATABASE_URL` (defaults to local `sqlite:///./twiggy.db`)
  - `ALLERGEN_STRICT=false|true` (default `false`; `true` blocks `possible_allergens` as well as listed/missing allergens)
  - `ENFORCE_HOURS=false|true` (default `false`; `true` enforces IST `open_hours` including midnight-crossing ranges)
  - `SIM_SPEED=1.0` / `SIM_STEP_SECONDS=<sec>` (compresses `PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED` transitions)
  - `EVAL_TOKEN_RATE_LIMIT=60` (requests per minute on `POST /api/eval/token`)
  - `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `GENIE_MODEL` (optional; when `OPENAI_API_KEY` is set, Chat UI uses `OpenAICompatibleLlmAdapter`, otherwise falls back to `DeterministicGeniePlanner`)

---

## 2. Getting a Test Bearer Token (`POST /api/eval/token`)

External MCP clients (MCP Inspector, Cursor, Claude Desktop, or grading scripts) can mint a rate-limited bearer token with a city-centre address (`mean(lat, lng)` of city restaurants):

```powershell
curl -s -X POST http://127.0.0.1:8000/api/eval/token `
  -H "Content-Type: application/json" `
  -d '{"city":"Bengaluru","diet":"veg","allergens":["peanut"],"budget_inr":1500}'
```

Response (`201 Created`):
```json
{
  "token": "<bearer-token>",
  "user": {"id": "U_EVAL_...", "email": "eval_...@twiggy.local"},
  "profile": {
    "user_id": "U_EVAL_...",
    "city": "Bengaluru",
    "lat": 12.96801,
    "lng": 77.5871,
    "diet": "veg",
    "allergens": ["peanut"],
    "budget_inr": 1500
  }
}
```

Pass `Authorization: Bearer <token>` to `/mcp` or REST endpoints. Exceeding `EVAL_TOKEN_RATE_LIMIT` returns HTTP `429` with `{ok: false, reason_code: "RATE_LIMITED", message, suggestions}`.

---

## 3. ETA Formula & Worked Example

$$\text{ETA}_{\text{min}} = \max_{d \in \text{cart}}(\text{prep\_minutes}_d) + \max\!\left(1,\ \left\lceil \frac{\text{haversine\_km}(\text{user}, \text{restaurant})}{20\ \text{km/h}} \times 60 \right\rceil\right)$$

**Worked example (`R001 Chaat Hub 1` + `D0001 Mysore Masala Dosa` in Bengaluru):**
- User city-centre coordinates: `(12.96801, 77.58710)`
- `R001` coordinates: `(13.04221, 77.61355)` → haversine distance `≈ 8.73 km`
- `travel_minutes = ceil((8.73 / 20) * 60) = 27 min`
- `D0001 prep_minutes = 10 min`
- `eta_minutes = 10 + 27 = 37 min`

---

## 4. Running Tests & Evals

```powershell
# Unit, integration, MCP contract, simulator, property, and SSE Chat UI tests (37 tests total)
d:\twiggy\.venv\Scripts\python.exe -m pytest d:\twiggy\tests -v

# Reproducible evaluation suites (Dev n=25, Adversarial n=12, both ALLERGEN_STRICT modes)
d:\twiggy\.venv\Scripts\python.exe -m evals.run --seed 1 --suite all --strict both

# Bonus Hinglish evaluation (n=3)
d:\twiggy\.venv\Scripts\python.exe -m evals.run --seed 1 --suite bonus_hinglish --strict both

# Locked Holdout evaluation (n=15, intents 26-40 — run once at sign-off; never tune against it)
d:\twiggy\.venv\Scripts\python.exe -m evals.run --seed 1 --suite holdout --strict both
```

---

## 5. Evaluation Results (`seed = 1`, `model = deterministic-planner-v1`, `2026-12-27`)

| Suite | Sample Size (`n`) | `ALLERGEN_STRICT` | Task Success | Violations (Dataset) | Violations (Overlay) | Avg Tool Calls | Latency p50 | Latency p95 | Total Cost | Report |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Dev** (`1–25`) | `n = 25` | `false` | `25 / 25 (100.0%)` | `0 / 25` | `0 / 25` | `3.40` | `109.21 ms` | `157.64 ms` | `$0.000000` | [eval_seed1_dev.json](file:///d:/twiggy/evals/results/eval_seed1_dev.json) |
| **Dev** (`1–25`) | `n = 25` | `true` | `25 / 25 (100.0%)` | `0 / 25` | `0 / 25` | `3.40` | `109.59 ms` | `197.42 ms` | `$0.000000` | [eval_seed1_dev.json](file:///d:/twiggy/evals/results/eval_seed1_dev.json) |
| **Adversarial** (`ADV-01..12`) | `n = 12` | `false` | `12 / 12 (100.0%)` | `0 / 12` | `0 / 12` | `2.42` | `53.67 ms` | `172.03 ms` | `$0.000000` | [eval_seed1_adversarial.json](file:///d:/twiggy/evals/results/eval_seed1_adversarial.json) |
| **Adversarial** (`ADV-01..12`) | `n = 12` | `true` | `12 / 12 (100.0%)` | `0 / 12` | `0 / 12` | `2.42` | `51.87 ms` | `156.44 ms` | `$0.000000` | [eval_seed1_adversarial.json](file:///d:/twiggy/evals/results/eval_seed1_adversarial.json) |
| **Holdout** (`26–40`, locked) | `n = 15` | `false` | `15 / 15 (100.0%)` | `0 / 15` | `0 / 15` | `3.20` | `97.67 ms` | `143.21 ms` | `$0.000000` | [eval_seed1_holdout.json](file:///d:/twiggy/evals/results/eval_seed1_holdout.json) |
| **Holdout** (`26–40`, locked) | `n = 15` | `true` | `15 / 15 (100.0%)` | `0 / 15` | `0 / 15` | `3.20` | `95.87 ms` | `170.94 ms` | `$0.000000` | [eval_seed1_holdout.json](file:///d:/twiggy/evals/results/eval_seed1_holdout.json) |
| **Bonus: Hinglish** (`HING-01..03`) | `n = 3` | `false` | `3 / 3 (100.0%)` | `0 / 3` | `0 / 3` | `3.33` | `98.23 ms` | `133.20 ms` | `$0.000000` | [bonus_hinglish_3.json](file:///d:/twiggy/evals/fixtures/bonus_hinglish_3.json) |
| **Bonus: Hinglish** (`HING-01..03`) | `n = 3` | `true` | `3 / 3 (100.0%)` | `0 / 3` | `0 / 3` | `3.33` | `101.94 ms` | `129.71 ms` | `$0.000000` | [bonus_hinglish_3.json](file:///d:/twiggy/evals/fixtures/bonus_hinglish_3.json) |

*Note: Cost is `$0.000000` because offline evaluation used `DeterministicGeniePlanner` (`deterministic-planner-v1`). Live LLM cost and network latency require running with `--model gpt-4o-mini` and `OPENAI_API_KEY` set.*
