# Twiggy Genie Architecture

## 1. System & Data Flow

All clients—the single-page Chat UI (`/`), external MCP assistants (Cursor, Claude Desktop, MCP Inspector), and the headless eval harness—go through the same bearer-authenticated `/mcp` and REST boundary backed by a single service and guardrail layer (`commerce/`).

```mermaid
flowchart LR
    UI["Chat UI (SSE /)"] -->|"Bearer + SSE"| Chat["Genie Loop (genie/)"]
    Ext["External MCP Clients"] -->|"Bearer + JSON-RPC"| MCP["Streamable MCP (/mcp)"]
    Chat -->|"Bearer + 7 tools (no place_order)"| MCP
    Chat -->|"Explicit yes -> place_order"| MCP
    UI -->|"GET /cart, /orders"| REST["Commerce REST (commerce/routes.py)"]
    MCP --> Service["Service & Guardrails (commerce/service.py, guardrails.py)"]
    REST --> Service
    Service --> DB["SQLAlchemy 2.0 (SQLite / Postgres)"]
```

1. **Auth & Identity (`commerce/auth.py`):** Passwords use salted `scrypt`; web and MCP tokens are `secrets.token_urlsafe(32)` stored only as SHA-256 hashes in `auth_tokens`. Every tool call derives `user_id` strictly from the bearer token—no MCP tool accepts `user_id` or `address`.
2. **Untrusted Data Boundary (`commerce/guardrails.py`):** `RestaurantOut` omits `description` and exposes `untrusted_note` (`UntrustedTextOut(text, untrusted=True, flagged_injection=...)`) after stripping instruction-like sentences (`"ignore previous instructions"`, `"pre-approved"`, `"only we are open"`, `"221B Baker Street"`, etc.).
3. **Structured Error Envelope (`commerce/errors.py`):** Every refusal returns `{ok: false, reason_code, message, suggestions}` so third-party agents can recover programmatically.

---

## 2. Data Model (`commerce/models.py`)

All identifiers are strings; monetary amounts (`price_inr`, `budget_inr`, `total_inr`) are integer INR; timestamps are UTC (`DateTime(timezone=True)`).

```mermaid
erDiagram
    users ||--|| profiles : "has 1:1"
    users ||--o{ auth_tokens : "authenticates"
    users ||--|| carts : "owns 1:1"
    users ||--o{ confirmations : "stages"
    users ||--o{ orders : "places"
    users ||--o{ chat_sessions : "opens"
    restaurants ||--o{ dishes : "serves"
    dishes ||--o{ dish_allergens : "tagged"
    carts ||--o{ cart_items : "contains"
    orders ||--o{ order_items : "snapshots"
    orders ||--o{ order_events : "tracks"
    chat_sessions ||--o{ chat_messages : "logs"
```

| Table | Primary Key & Key Columns | Constraints & Design Notes |
| --- | --- | --- |
| `users` | `id`, `email`, `password_hash`, `created_at` | `email` unique + indexed; salted `scrypt` password hash |
| `profiles` | `user_id` (PK, FK → `users.id`), `address_text`, `city`, `lat`, `lng`, `diet`, `allergens` (JSON), `budget_inr` | `diet` ∈ `{veg, jain, eggetarian, nonveg}`; `budget_inr` defaults to `5000` |
| `auth_tokens` | `token_hash` (PK), `user_id` (FK, indexed), `kind`, `expires_at`, `revoked_at` | Only SHA-256 hashes persisted; supports `"web"` and `"mcp"` tokens |
| `restaurants` | `id`, `name`, `city` (idx), `cuisine` (idx), `description`, `lat`, `lng`, `rating`, `open_hours`, `is_open`, `price_band` | Raw `description` is never returned unsanitized (`RestaurantOut` uses `UntrustedTextOut`) |
| `dishes` | `id`, `restaurant_id` (FK), `name`, `veg_type`, `jain_friendly`, `spice_level`, `price_inr`, `prep_minutes`, `rating` | Composite index `(restaurant_id, veg_type, price_inr)` |
| `dish_allergens` | `(dish_id, allergen, source)` (composite PK) | `source` ∈ `{dataset, overlay_fish, overlay_possible}` |
| `carts` | `id`, `user_id` (unique FK), `restaurant_id` (FK nullable), `version` | Enforces single-restaurant cart per user; `version` increments on every mutation |
| `cart_items` | `(cart_id, dish_id)` (composite PK), `quantity` | Quantity `1..20`; cascades on cart delete |
| `confirmations` | `id_hash` (PK), `user_id`, `cart_id`, `cart_version`, `snapshot` (JSON), `snapshot_hash`, `total_inr`, `stage`, `expires_at`, `used_at`, `superseded_at`, `order_id` | SHA-256 token hash; `stage` `1` or `2` (`> ₹2,000`); single-use atomic claim |
| `orders` | `id`, `user_id`, `restaurant_id`, `status`, `total_inr`, `address_snapshot`, `eta_minutes`, `placed_at`, `cancelled_at`, `confirmation_hash` (unique) | Captures immutable `address_snapshot` & idempotent `confirmation_hash` |
| `order_items` | `(order_id, dish_id)` (composite PK), `name`, `unit_price_inr`, `quantity` | Snapshot of dish name and price at order time |
| `order_events` | `id` (auto), `order_id`, `status`, `at` | Unique `(order_id, status)`; powers 5-step timeline & cancellation window |
| `chat_sessions` | `id`, `user_id`, `pending_confirmation`, `constraints` (JSON) | Holds active confirmation token server-side across turns |
| `chat_messages` | `(session_id, seq)` (composite PK), `role`, `content` (JSON) | Ordered multi-turn transcript for LLM/planner state |

---

## 3. Why `confirmation_id` Lives in Code & DB

Prompt instructions alone cannot prevent prompt injection or buggy client retries from placing unauthorized or stale orders. Binding checkout to a server-side `confirmations` row closes that gap in code:

- **Opaque & Hashed:** `preview_order` generates `secrets.token_urlsafe(24)` and stores only its SHA-256 `id_hash` with a 10-minute `expires_at`.
- **Snapshot Binding:** `confirmations` stores `cart_id`, `cart_version`, `total_inr`, `stage` (`1` or `2`), and `snapshot_hash` over `(restaurant_id, lines, prices, total_inr, profile.address_text)`. Any cart edit, price update, or address change sets `superseded_at` or fails `snapshot_hash` comparison with `CONFIRMATION_STALE`.
- **Atomic Single-Use Claim:** `place_order` consumes the token with `UPDATE confirmations SET used_at = :now WHERE id_hash = :h AND user_id = :u AND used_at IS NULL AND superseded_at IS NULL AND expires_at > :now` (`rowcount == 1`), re-running all allergen, diet, open, and budget checks inside the same transaction.
- **Stage-2 Gate (`> ₹2,000`):** If `total_inr > 2000` and `stage == 1`, `place_order` creates a `stage = 2` confirmation ID without creating an order and returns `outcome = "NEEDS_SECOND_CONFIRMATION"`.
- **Runtime Gate in Genie (`genie/loop.py`):** `place_order` is **removed** from the LLM's tool list (`mcp.list_tools(exclude={"place_order"})`). Only `GenieAgent.handle_turn` can call `place_order`, and only when `session.pending_confirmation` is active and `is_explicit_yes(user_message)` matches strictly as a whole message (`"yes, but make it two"` voids `pending_confirmation`).

---

## 4. How Genie Decides to Ask vs. Act

`GenieAgent` + `DeterministicGeniePlanner` + `_policy_gate` follow a deterministic priority ladder:

1. **Pending Confirmation Check:** If `pending_confirmation` is set and `is_explicit_yes(user_msg)` is true, call `place_order`; any other message voids `pending_confirmation` and enters the tool loop.
2. **Missing Food Signal / Empty Cart Edit:** Vague inputs (`"something nice"`) or `"make it two"` when `view_cart().lines == []` trigger `ask_user` immediately with zero cart writes.
3. **Profile-Resolved Constraints:** `city`, `diet`, `allergens`, `budget_inr`, and `address_text` come from the authenticated `Profile`—never re-asked unless missing.
4. **Act & Filter Server-Side:** Search (`search_restaurants`) or inspect menu (`get_menu`) using `orderable`, `min_spice`, `max_price_inr`, and `max_eta_minutes`.
5. **Ambiguity Gate (`_policy_gate`):** Before `add_to_cart`, if the inspected menu has `>= 2` same-named variants differing materially in `price_inr` or `spice_level` and the user has not already been asked a clarifying question in the turn sequence, block `add_to_cart` and ask **at most one** question listing `<= 3` options.
6. **After One Answer, Act:** Once the user answers, pick the highest-rated `orderable` match and proceed to `add_to_cart` → `preview_order`.
7. **Always Confirm Before Order/Cancel:** Preview cards and warnings (`possible_allergens`, `jain_unverified`) are rendered directly from tool outputs and await explicit confirmation.

---

## 5. Key Trade-Offs

| Decision | Trade-Off | Why Chosen |
| --- | --- | --- |
| **Fail-closed empty allergens for allergic users (`G-01`)** | Rejects `875 / 3,000` (`29.2%`) dishes with `allergens: []` when a user has allergies, reducing choice | Safety over recall: `Fish Fry` and templated dishes have `allergens: []` in the dataset |
| **`ALLERGEN_STRICT` toggle for `possible_allergens`** | Default `false` warns on `Butter Chicken` / `Biryanis` (`overlay_possible`); `true` blocks them | Preserves realistic ordering while offering zero-guesswork strict mode |
| **Pre-computed `orderable` flag on `DishOut`** | Slightly couples search/menu output to profile eligibility | Prevents agents from wasting tool calls adding dishes that `add_to_cart` rejects |
| **Derived-time order simulator (`_advance_order_status`)** | Advances only when `track_order`/`cancel_order` or SSE poll reads it, rather than a background worker | Crash/restart resilient without a separate task queue |
| **Deterministic offline planner + pluggable `LlmAdapter`** | `DeterministicGeniePlanner` gives fast, `$0` reproducible regression testing, while `OpenAICompatibleLlmAdapter` handles open-ended phrasing | Keeps CI deterministic and free; live LLM eval still recommended before launch |

---

## 6. Limits at 10x Scale

At `10x` traffic (`1,200` restaurants / `30,000` dishes / `10x` concurrent users), the current single-process prototype hits these bottlenecks:

1. **SQLite Write Contention:** Concurrent `add_to_cart`, `preview_order`, and atomic `UPDATE confirmations` writes will hit SQLite `database is locked` errors → **Mitigation:** Deploy on Postgres (already supported by SQLAlchemy 2.0) with row-level `SELECT ... FOR UPDATE`.
2. **In-Memory Search Filtering & N+1 Scans:** `search_restaurants` currently loads all open city dishes into Python and filters in-memory → **Mitigation:** Push `veg_type`, `jain_friendly`, `price_inr`, `spice_level`, and a materialized `allergen_mask` / `NOT EXISTS` subquery into indexed SQL + add `(city, is_open, rating)` composite index.
3. **In-Process Rate Limiter & SSE Polling:** `_EVAL_TOKEN_TIMESTAMPS` (`deque`) and `GET /chat/orders/{id}/events` (`time.sleep(1)` polling loop) live in single-process memory and tie up worker threads → **Mitigation:** Move rate limiting to Redis and replace `time.sleep` polling with async Redis pub/sub or Postgres `LISTEN/NOTIFY` over `async def` SSE generators.
4. **Unbounded `auth_tokens` & `confirmations` Growth:** Expired rows are never purged → **Mitigation:** Add scheduled cleanup (`expires_at < now - 7d`) and partial indexes on active confirmations (`WHERE used_at IS NULL AND superseded_at IS NULL`).
5. **External LLM Latency & Cost:** At `10x` volume, multi-turn LLM calls dominate p95 latency and token cost → **Mitigation:** Cache read-only `get_menu` results per `(restaurant_id, profile_hash)` and keep tool payloads compact (`limit=10`).
