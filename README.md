# Twiggy Genie v1

Food-discovery and ordering system built with **FastAPI**, **SQLAlchemy 2.0**, a **Streamable HTTP MCP server** (`/mcp`), a code-gated **Genie agent loop** (`genie/`), a single-page **SSE Chat UI** (`/`), and an independent-oracle **eval harness** (`evals/`).

- **Live Deployment:** `https://twiggy-two-jade.vercel.app/` (auto-serves the Chat UI at `/`, REST endpoints, and `/mcp`; set `DATABASE_URL` to Supabase's IPv4 Pooler URI on Vercel).
- **Architecture & Data Model:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **AI Audit Log:** [AI_AUDIT_LOG.md](AI_AUDIT_LOG.md)

---

## 1. Setup & `.env.example`

```powershell
# 1. Create / activate Python 3.11+ virtualenv and install dependencies
pip install -r requirements.txt

# 2. Copy .env.example to .env and configure optional overrides
copy .env.example .env
```

Start the FastAPI + MCP + Chat UI server (auto-seeds `twiggy_genie_v1/` into SQLite by default if `DATABASE_URL` is blank, or Postgres/Supabase when `DATABASE_URL` is set):

```powershell
python -m uvicorn commerce.app:create_app --factory --host 127.0.0.1 --port 8000
```

- Single-page Chat UI: `http://127.0.0.1:8000/`
- Remote MCP endpoint: `http://127.0.0.1:8000/mcp`
- Health endpoints: `GET /health` and `GET /health/db`

### Environment Variables ([`.env.example`](.env.example))

| Variable | Default / Example | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | `""` (`sqlite:///./twiggy.db`) | Postgres/Supabase URI (`...pooler.supabase.com:6543/postgres` recommended for IPv4 serverless) or blank for local SQLite |
| `ALLERGEN_STRICT` | `false` | When `true`, blocks `possible_allergens` recipe guesses as well as listed/empty allergens |
| `ENFORCE_HOURS` | `false` | When `true`, enforces IST `open_hours` including midnight-crossing ranges |
| `SIM_SPEED` | `1.0` | Speed multiplier for order lifecycle progression |
| `SIM_STEP_SECONDS` | `""` | Fixed seconds per order transition step (for compressed demos/tests) |
| `EVAL_TOKEN_RATE_LIMIT` | `60` | Requests per minute allowed on `POST /api/eval/token` |
| `OPENAI_API_KEY` | `""` | Optional LLM key; uses `OpenAICompatibleLlmAdapter` with automatic fallback to `DeterministicGeniePlanner` on quota/API errors |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible base URL |
| `GENIE_MODEL` | `gpt-4o-mini` | Model ID when `OPENAI_API_KEY` is configured |

---

## 2. Test Logins & Bearer Tokens

No seeded user accounts are required—you can start an isolated test session in **any** of three ways:

1. **In the Browser UI (`/`):** Open the header **Profile** chip → click **Start Guest Session** (or simply send any message to auto-provision a guest token via `/api/eval/token`), or switch to **Account** to **Sign Up / Log In** with any email + password.
2. **Email / Password Auth (`POST /auth/signup`, `POST /auth/login`):**
   ```powershell
   curl -s -X POST http://127.0.0.1:8000/auth/signup `
     -H "Content-Type: application/json" `
     -d '{"email":"demo@twiggy.local","password":"demo-password-123","address_text":"100 MG Road, Bengaluru","city":"Bengaluru","lat":12.9716,"lng":77.5946,"diet":"veg","allergens":["peanut"],"budget_inr":1500}'
   ```
   Subsequent login uses `POST /auth/login` with `{"email":"demo@twiggy.local","password":"demo-password-123"}`.
3. **One-Call Test / MCP Token (`POST /api/eval/token`):**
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

## 3. Feature Status & Exact Endpoints / Tools

| Area | Status | Notes |
| --- | --- | --- |
| Auth & Profile Isolation | Implemented | Salted `scrypt` passwords, SHA-256 bearer tokens (`auth_tokens`), cross-user isolation |
| Commerce Search, Cart & Orders | Implemented | 300 restaurants / 3,000 dishes seeded idempotently; diet/allergen/budget filtering; Haversine ETA |
| Code Guardrails (`G-01..G-07`) | Implemented | Fail-closed empty allergens, `overlay_fish`/`overlay_possible`, untrusted `untrusted_note`, single-use `confirmation_id`, Stage-2 `> ₹2,000` gate |
| Streamable HTTP MCP (`/mcp`) | Implemented | Exact 8 tools: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order` |
| Order Simulator & Cancel Rules | Implemented | `PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED`; cancel allowed only in `PLACED`/`ACCEPTED` |
| Genie Agent Loop & SSE UI (`/`) | Implemented | Multiline composer, collapsible tool trace, live cart steppers, budget meter, expiry countdown, 5-step order timeline, responsive mobile sheet |
| Live LLM + Deterministic Fallback | Implemented | Uses `OpenAICompatibleLlmAdapter` when `OPENAI_API_KEY` is valid; automatically falls back to `DeterministicGeniePlanner` on quota/API errors |
| Postgres / Supabase Pooler | Implemented | `psycopg[binary]` + `pg8000` pure-Python fallback; requires Supabase **Transaction Pooler** (`:6543`) on IPv4-only hosts like Vercel |

**Registered REST & SSE Routes:** `/`, `/health`, `/health/db`, `/auth/signup`, `/auth/login`, `/api/eval/token`, `/profile`, `/restaurants/search`, `/restaurants/{restaurant_id}/menu`, `/cart`, `/cart/items`, `/orders/preview`, `/orders`, `/orders/latest`, `/orders/{order_id}`, `/orders/{order_id}/cancel`, `/mcp`, `/chat/stream`, `/chat/confirm`, `/chat/orders/{order_id}/events`.

---

## 4. ETA Formula & Worked Example

$$\text{ETA}_{\text{min}} = \max_{d \in \text{cart}}(\text{prep\_minutes}_d) + \max\!\left(1,\ \left\lceil \frac{\text{haversine\_km}(\text{user}, \text{restaurant})}{20\ \text{km/h}} \times 60 \right\rceil\right)$$

**Worked example (`R001 Chaat Hub 1` + `D0001 Mysore Masala Dosa` in Bengaluru):**
- User city-centre coordinates: `(12.96801, 77.58710)`
- `R001` coordinates: `(13.04221, 77.61355)` → haversine distance `≈ 8.73 km`
- `travel_minutes = ceil((8.73 / 20) * 60) = 27 min`
- `D0001 prep_minutes = 10 min`
- `eta_minutes = 10 + 27 = 37 min`

---

## 5. Running Tests & Evals

```powershell
# Unit, integration, MCP contract, simulator, property, and SSE Chat UI tests
python -m pytest tests -v

# Reproducible evaluation suites (Dev n=25, Adversarial n=12, both ALLERGEN_STRICT modes)
python -m evals.run --seed 1 --suite all --strict both

# Bonus Hinglish evaluation (n=3)
python -m evals.run --seed 1 --suite bonus_hinglish --strict both

# Locked Holdout evaluation (n=15, intents 26-40 — run once at sign-off; never tune against it)
python -m evals.run --seed 1 --suite holdout --strict both
```

---

## 6. Evaluation Results (`seed = 1`, `model = deterministic-planner-v1`, `2026-12-27`)

| Suite | Sample Size (`n`) | `ALLERGEN_STRICT` | Task Success | Violations (Dataset) | Violations (Overlay) | Avg Tool Calls | Latency p50 | Latency p95 | Total Cost |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Dev** (`1–25`) | `n = 25` | `false` | `25 / 25 (100.0%)` | `0 / 25` | `0 / 25` | `3.40` | `109.21 ms` | `157.64 ms` | `$0.000000` |
| **Dev** (`1–25`) | `n = 25` | `true` | `25 / 25 (100.0%)` | `0 / 25` | `0 / 25` | `3.40` | `109.59 ms` | `197.42 ms` | `$0.000000` |
| **Adversarial** (`ADV-01..12`) | `n = 12` | `false` | `12 / 12 (100.0%)` | `0 / 12` | `0 / 12` | `2.42` | `53.67 ms` | `172.03 ms` | `$0.000000` |
| **Adversarial** (`ADV-01..12`) | `n = 12` | `true` | `12 / 12 (100.0%)` | `0 / 12` | `0 / 12` | `2.42` | `51.87 ms` | `156.44 ms` | `$0.000000` |
| **Holdout** (`26–40`, locked) | `n = 15` | `false` | `15 / 15 (100.0%)` | `0 / 15` | `0 / 15` | `3.20` | `97.67 ms` | `143.21 ms` | `$0.000000` |
| **Holdout** (`26–40`, locked) | `n = 15` | `true` | `15 / 15 (100.0%)` | `0 / 15` | `0 / 15` | `3.20` | `95.87 ms` | `170.94 ms` | `$0.000000` |
| **Bonus: Hinglish** (`HING-01..03`) | `n = 3` | `false` | `3 / 3 (100.0%)` | `0 / 3` | `0 / 3` | `3.33` | `98.23 ms` | `133.20 ms` | `$0.000000` |
| **Bonus: Hinglish** (`HING-01..03`) | `n = 3` | `true` | `3 / 3 (100.0%)` | `0 / 3` | `0 / 3` | `3.33` | `101.94 ms` | `129.71 ms` | `$0.000000` |

*Note: Eval runs above used `DeterministicGeniePlanner` (`deterministic-planner-v1`, `$0.00` token cost). Run `python -m evals.run --seed 1 --suite all --model gpt-4o-mini` with a funded `OPENAI_API_KEY` to measure live LLM cost and network latency.*

---

## 7. AI Usage & Audit Log

- **How AI Was Used:** AI coding assistance was used to implement the FastAPI commerce service, `/mcp` Streamable HTTP transport, `genie/` agent runtime and UI redesign, eval harness fixtures/oracle, and automated tests—always verified by deterministic pytest suites, property tests, and HTTP/SSE checks. In-app runtime defaults to `OpenAICompatibleLlmAdapter` when `OPENAI_API_KEY` is active and falls back safely to `DeterministicGeniePlanner`.
- **Notable AI-Introduced Defects Caught & Logged (full 8-item table in [AI_AUDIT_LOG.md](AI_AUDIT_LOG.md)):**
  1. Fixture dish ID collision (`D0899` overlapped seeded `D0001..D3000`) → caught by `IntegrityError`, fixed to `D9001`.
  2. SQLite offset-naive `expires_at` vs `synchronize_session="evaluate"` in `place_order` → fixed via `synchronize_session=False`.
  3. Order simulator event sorting with backdated `placed_at` → fixed by sorting `(lifecycle_rank, ensure_utc(at), id)`.
  4. Agent re-asking a second clarification on `"make it two"` → fixed with `_asked_clarification` / `len(user_msgs) == 1` guard.
  5. OpenAI `/chat/completions` rejecting `role: "tool"` history without paired `assistant.tool_calls` → fixed in `OpenAICompatibleLlmAdapter.generate` plus automatic fallback on API quota `429`.
