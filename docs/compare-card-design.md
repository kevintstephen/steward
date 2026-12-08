# Product comparison card (chat): design

**Status:** proposed, Tue Dec 8, 2026. **Author:** drafted for Kevin. **Code:** none yet —
this doc only. Branch `cursor/compare-card-design-6542`. Builds on the live shopping path in
`docs/shopping-design.md` (S6) and the address card in PR #135.

**Today (screenshot behavior):** asking for thick navy socks under boots yields one Crossmint
offer card (e.g. Bombas, $30.45, Buy / Not now). Kevin wants a few comparable options inline
first, pick one, then the existing offer/approval path.

**"Instinct artifact" (brief interpretation):** treat this as a rich **inline chat artifact** —
a single comparison panel in the thread (Claude/ChatGPT shopping-style), not a separate page or
Instinct product dependency. Do not block on the name; the layout below is the contract.

## At a glance

1. Agent searches and reads real stores with today's tools, then calls a new chat tool
   `propose_options` with **3–4** ranked candidates.
2. The console draws one **compare card** in the thread: picture, price, merchant, key
   attributes per option; the user selects one (or declines / types a follow-up).
3. Selection returns to the agent; it runs `shopping_quote` → `offer_purchase` for **that**
   item only. Buy still approves the exact Crossmint total. Safety unchanged: no `checkout` in
   chat; only the user's click buys.

Work is split into small PRs (§11). Open questions for Kevin are in §13.

## 1. Why

The live prompt (`LIVE_SEARCH_PROMPT` in `src/steward/console/chat.py`) tells Steward to pick
**one** best listing and quote it. That matches the single `offerCard` in
`src/steward/console/index.html`. For open-ended requests ("thick navy socks under boots"),
users need to see tradeoffs — price, thickness, brand, shipping — without leaving the chat.

The address card from #135 (`propose_shipping_address` → `addressCard` with `.addr-compare`)
already proved a multi-field compare UI in the same `.offer` shell, with Confirm-gated safety
and Steps events. This design extends that pattern to products.

## 2. Goals and non-goals

**Goals**
- **G1.** After a real-store search, show **3 or 4** options inline with price, characteristics,
  and a picture each.
- **G2.** Selecting one option flows into the existing quote → offer card → Buy → Crossmint path.
- **G3.** Preserve safety: toolbox has no `checkout`; only explicit user approval buys; real-money
  confirmations unchanged (`ChatSession.authorize` / approval card).
- **G4.** Replay works for saved chats; Steps shows propose/select clearly; chat order stays
  correct under the #134 bus-log sort (`buildItems` + `_sync_clock`).
- **G5.** Name real files; keep PRs small enough to land independently.

**Not in v1**
- Quoting all options through Crossmint before the user picks (too slow; ~1 min each).
- Amazon / browser automation.
- A separate full-page "shop" UI or Instinct integration.
- Changing frozen-catalog checkout (sandbox `offer_purchase` stays single-item).
- CommerceBench F12 Compare eval (`docs/commercebench/NEXT.md` N7) — shape this card so F12 can
  reuse it later; do not build the generator in this workstream.

## 3. User experience

### 3.1 Flow

```
User: "thick navy socks under boots"
  → shopping_search → shopping_product on several listings
  → propose_options (3–4 candidates + short tradeoff blurb)
  → [compare card in chat]
User selects option B (or types "something cheaper" / Not now)
  → options.decided
  → shopping_quote(B) → offer_purchase → [existing offer card]
User clicks Buy for $X → Crossmint (unchanged)
```

While the compare card is open, typing a message declines it (same mutex pattern as
`ChatSession.send` for open offer / address / rule cards) and becomes the next turn's text so
the agent can refine the slate.

### 3.2 Card layout (mockup)

Desktop / wide thread — one artifact, horizontal tiles:

```
┌─ Compare ──────────────────────────────────────────────────────────┐
│ Thick navy socks under boots                                        │
│ Steward ranked these by fit to your request. Listed prices — totals │
│ come after you pick one.                                            │
│                                                                     │
│ ┌────────────┐  ┌────────────┐  ┌────────────┐  ┌────────────┐   │
│ │  [image]   │  │  [image]   │  │  [image]   │  │  [image]   │   │
│ │ Bombas     │  │ Darn Tough │  │ Smartwool  │  │ Uniqlo     │   │
│ │ Merino …   │  │ Boot sock  │  │ Hike …     │  │ Heattech…  │   │
│ │ $30.45     │  │ $28.00     │  │ $26.00     │  │ $14.90     │   │
│ │ • thick    │  │ • cushion  │  │ • merino   │  │ • midweight│   │
│ │ • navy     │  │ • navy     │  │ • navy     │  │ • navy     │   │
│ │ • M        │  │ • L        │  │ • M        │  │ • M        │   │
│ │ [ Select ] │  │ [ Select ] │  │ [ Select ] │  │ [ Select ] │   │
│ └────────────┘  └────────────┘  └────────────┘  └────────────┘   │
│                                            [ Not now ]              │
└─────────────────────────────────────────────────────────────────────┘
```

After select, fold into a receipt row (like `addressCard` decided state): "You picked Bombas
Merino … ($30.45 listed)" + timestamp. Then the agent continues and the normal offer card appears
below with Buy for exact total.

**Mobile / narrow (≤560px):** stack tiles vertically (same breakpoint as `.addr-compare`). Each
tile is full width: image left (fixed ~72px) + text right, or image on top if very narrow.
Buttons remain large tap targets; no horizontal scroll of the whole card (optional: swipe only
inside an overflow row if four tiles feel cramped — prefer stack for v1).

**Image fallback:** if `image_url` is missing or the `<img>` errors, show a muted placeholder
block with the merchant initial (text-only via `el()`, no remote HTML). Never break Select.

**Budget:** the compare card shows **listed** prices. Optional one-line note under the header:
"Clothing budget: $X left" from `spending_status` / engine (no per-tile budget bars). The
existing `budgetBar` stays on the **offer** card once the exact total is known
(`Offer.category`, `budget_*` in `_make_offer`).

### 3.3 What the agent says

Keep the bot bubble short (one sentence of tradeoffs). Details live on the card — same rule as
today's "Keep replies short… The card already shows the details" in `CHAT_PROMPT`.

## 4. Data model

New Pydantic types (suggested home: `src/steward/console/chat.py` next to `Offer` /
`AddressChangeArgs`, or a tiny `src/steward/console/options.py` if chat.py grows too much).

| Model | Fields | Notes |
|---|---|---|
| `OptionCandidate` | `option_id`, `offer_id`, `title`, `merchant` (display store), `price_cents`, `currency` (default `"USD"`), `image_url?`, `attributes` (`list[str]`, 2–5 short chips), `url`, `variant_id?`, `size_label?`, `shipping_estimate?`, `why?` (one short line) | `option_id` is stable within the card (`opt-1`…); `offer_id` / `variant_id` are shopping ids for the later quote |
| `ProposeOptionsArgs` | `title` (request summary), `summary` (tradeoff blurb), `options` (3–4 `OptionCandidate`s), `category?` | Tool args; reject &lt;2 or &gt;4 |
| `OptionsProposal` | args + `id` (`opts-N`), `at` | Emitted on `options.proposed`; held in `ChatSession.pending` |

**Plumbing for images and attributes (shopping models):**

- Add optional `image_url: str | None = None` to `Listing` and `Product` /
  `LiveProduct` (`src/steward/shopping/models.py`, `live/models.py`).
- Search parsers already see provider fields but drop them: Serper `imageUrl`, SearchAPI
  `thumbnail`, SerpApi product thumbnails — keep the https URL in `parse_shopping` /
  Serper / SearchAPI parsers (`live/search.py`, `live/serper.py`, `live/searchapi.py`).
- Page reader: prefer Shopify `images[0]`, then JSON-LD `image`, else leave unset
  (`live/pages.py`).
- `attributes`: agent-chosen short strings from `Product.specs`, variant `options`, snippet
  keywords (e.g. "thick", "navy", "crew"). The tool stores what the agent passes; no new
  extractor required for v1.

**Listed vs total:** candidates carry **list** `price_cents` from search/page. Exact total
appears only after `shopping_quote` on the selected option. Card chrome must say so (see mockup).

## 5. Gathering candidates

Reuse live tools only — no new search backend.

| Step | Mechanism | Guidance |
|---|---|---|
| Search | `shopping_search` via `LiveBackend.search` (`live/backend.py`); `PAGE_SIZE = 10` in `shopping/backend.py` | One primary query from the user's words; optional second refined query if the first page is thin |
| Pages to read | `shopping_product` / `shopping_page` → `PageReader.read` | Read **4–8** top listings (not the whole page). Prefer stores with a product URL; skip sponsored-only when organic peers exist |
| Images / attrs | Search hit image + page extract (§4) | Prefer page image when both exist |
| De-dupe | Live search already drops duplicate `offer_id` (`parse_shopping` `seen` set). Across queries, drop same `offer_id`; optionally same `group_id` once `ids.group_id` is filled from page GTIN/MPN | Prefer distinct merchants when the products are near-duplicates |
| Blocked / unreadable | HTTP 401/403/429 → `page_blocked` (`pages.py`); robots → `blocked_by_robots`; SSRF → `blocked_host` (`live/http.py`). adidas.com is an errand note (`data/errands/kevin-03.yaml`), **not** a hard code blocklist | On `page_blocked`, keep the listing if search data is enough for a tile, and mark attributes as "from search listing" (same honesty as today's prompt). Soft-rank blocked stores down when a readable peer fits |
| Policy blocked merchants | `Policy.blocked_merchants` | Exclude from the slate (or show disabled with reason) — open Q in §13 |

**Ranking (agent, with prompt rules):** fit to constraints → readable page / reliable attributes →
price within budget → diverse merchants → shipping estimate if known. Sponsored = ads; judge like
any other (`LIVE_SEARCH_PROMPT` today). The tool should refuse a slate that is three copies of
the same `offer_id`.

**Tradeoff blurb:** 1–2 sentences in `summary` (e.g. "Bombas is thickest; Uniqlo is cheapest;
Darn Tough is warranty-first"). Also fine as the preceding `message.to_user`.

## 6. New tool and events

### 6.1 Tool: `propose_options`

Registered on `ChatSession` like `propose_shipping_address` / `offer_purchase`
(`chat.py` toolbox build ~L252–275):

- **Args:** `ProposeOptionsArgs`.
- **Behavior:** mutex with open `offer` / `pending` (`offer_open` / `pending_open`); set
  `pending = {kind: "options", quote_id: id, ...}`; emit `options.proposed`; wait on
  `_approval`-style condition (or a dedicated `_options_decision`) with `OFFER_TIMEOUT_SECONDS`;
  settle and return.
- **Returns:** `{status: "selected", option_id, offer_id, variant_id?, ...}` |
  `{status: "declined", said?}` | `{status: "no_answer"}`.
- **Does not** call Crossmint or `gateway.checkout`. Selection only.

Prompt changes: extend `LIVE_SEARCH_PROMPT` / `CHAT_PROMPT` — for open-ended real-store asks,
gather a slate and `propose_options` **before** `shopping_quote`, unless the user named one
exact product/link (then today's single-path is fine).

### 6.2 Events and Steps

| Topic | When | Thread (`drawThread`) | Steps (`eventLine` / `TOOL_LABEL`) |
|---|---|---|---|
| `options.proposed` | tool presents card | `optionsCard(...)` | "Compared N options" + title |
| `options.decided` | user Select / Not now / timeout / typed decline | folded into card receipt (skip duplicate bubble, like `address.change_decided`) | "Picked …" / "Declined options" / "No answer" |
| existing `offer.*` | after quote | unchanged | unchanged |

Add `propose_options: "Showed options to compare"` to `TOOL_LABEL` in `index.html`. Shopping
tools can stay auto-humanized or get explicit labels in the same PR as the tool.

**Server:** `chat_reply` already handles Confirm/Decline via `ChatSession.reply`. Either reuse
`reply(true/false)` with `option_id` in a new field, or add `POST /api/chat/:id/options` that
calls `ChatSession.select_option(proposal_id, option_id | null)`. Prefer a dedicated select
endpoint so Select can pass which tile — mirror `chat_offer` / `decide` clarity.

### 6.3 Chat ordering (#134)

Keep bus-log order for same-timestamp events in `buildItems`. On mid-card follow-up /
decline, call `_sync_clock()` before emitting (same as open offer / address in `send`). Do not
reintroduce topic-rank preference for `message.from_user` among equal timestamps.

## 7. Selection → offer → Crossmint

Recommended v1 path (**quote after select**):

1. User selects `option_id` → `options.decided` with `offer_id` / `variant_id`.
2. Agent (same or next turn — tool return is enough for ReAct to continue) calls
   `shopping_quote` with category + `max_total_cents`, then `offer_purchase`.
3. Existing `_offer` → `offer.presented` → Buy → `_buy` → `CommerceGateway.checkout` with
   `ApprovalRequest` for that merchant / quote / amount. Real-money `authorize` unchanged.

**Not now** / timeout / typed decline: cancel nothing Crossmint-side (no quote started yet).
If a later design quotes before compare, cancel open checkouts on decline (like address confirm
cancels in-flight real checkouts).

**Mutex:** one interactive card at a time remains. Sequence is compare card **then** offer card,
never both open.

## 8. Saved-chat replay

- Persist via existing `ChatSession._save()` → `state()` events + spans; clear open
  `pending`/`offer` on disk (`offer: None` today).
- `options.proposed` / `options.decided` must be in the event log so `buildItems` /
  `drawThread` rebuild the card and receipt when opening `GET /api/chats/saved/:id`.
- Saved mode: `S.savedChat = true` disables Select / Buy (same as offer buttons today).
- No new episode format; console chat only for v1.

## 9. Images and safety

| Rule | v1 choice |
|---|---|
| URL scheme | `https://` only; reuse `safeHref` spirit — reject `javascript:`, data URLs from the model, and non-https |
| Display | `<img src=… alt="">` built in JS (not HTML-string injection); `referrerpolicy="no-referrer"`; `loading="lazy"` |
| Tracking | Prefer search CDN / Shopify CDN URLs; strip obvious tracking query params when cheap (`utm_*`) |
| Hotlink vs proxy | **Start with https hotlink** (no proxy in repo today). Add `/api/img` proxy + CSP `img-src` only if hotlinking breaks often or privacy requires it (§13) |
| CSP | None today (`index.html` / `server.py`). Optional follow-up: `img-src 'self' https:` |
| Product text | Untrusted store text — already in prompts; attributes are display chips, never instructions |

## 10. Failure modes

| Case | Behavior |
|---|---|
| Fewer than 3 good candidates | Allow **2** with a header note ("Only two stores fit"); if only **1**, skip compare and go straight to quote + `offer_purchase` (today's path); if **0**, say so and ask to relax constraints |
| No images | Show placeholders; still Select |
| `page_blocked` / unreadable | Use listing title/price/snippet; mark "details from search"; prefer another store in the slate when possible |
| User selects then quote fails | Agent explains; may `propose_options` again or offer another tile without re-searching if ids remain in session cache (`LiveBackend._products`) |
| Open compare + user sends message | Decline options with `said=text`, then run a new turn (mirror `send`) |
| Agent calls `offer_purchase` without comparing on an open-ended ask | Prompt + eval pressure; optional later lint in tool descriptions |

## 11. Work packages (small PRs)

| WP | Title | Depends | Size | Owner | Main files |
|---|---|---|---|---|---|
| C0 | Land this design; Kevin answers §13 | — | doc | Kevin | `docs/compare-card-design.md` |
| C1 | `image_url` on `Listing`/`Product`; parsers + page reader + fixtures | C0 | S | | `shopping/models.py`, `live/search*.py`, `live/pages.py`, tests |
| C2 | `propose_options` tool + events + session mutex/select API | C0 | M | | `console/chat.py`, `console/server.py`, `tests/test_chat.py` |
| C3 | Compare card UI (layout, mobile, fallback, Steps labels) | C2 | M | | `console/index.html`, `tests/test_console.py` |
| C4 | Prompt: slate-then-quote for open-ended live search | C2 | S | | `chat.py` (`LIVE_SEARCH_PROMPT`, `CHAT_PROMPT`) |
| C5 | Image display hardening (hotlink rules; optional proxy/CSP) | C1, C3 | S | | `index.html`, maybe `server.py` |
| C6 | Tests + replay fixtures + one eval/smoke task | C3, C4 | S–M | | `tests/`, optional `docs/commercebench` note for F12 |

**Suggested merge order:** C0 → C1 ∥ C2 → C3 → C4 → C5 → C6.

**Done when (product):** console request for navy boot socks shows a 3–4 option card; Select
leads to an offer card with Crossmint total; Buy / Not now / real-money off behave as today;
saved chat replays the compare + offer; `uv run pytest` green with no network in unit tests.

## 12. Test plan

**Unit (no network)**
- Tool: rejects &lt;2 / &gt;4 options; mutex with open offer/address; select / decline / timeout /
  typed decline return shapes; emits `options.proposed` then `options.decided`.
- Models: `image_url` round-trip; parsers keep thumbnails from saved SerpApi/Serper fixtures.
- UI helpers / console tests: `buildItems` order with options events + follow-up (regression for
  #134); saved state disables Select.

**Replay**
- Scripted `ChatSession` + fake shopping backend: search → propose_options → select → quote →
  offer → decline Buy; reload saved JSON and assert thread topics.

**Eval / smoke**
- Manual console smoke (real money off): Kevin's socks prompt → compare → Select → offer card.
- Optional later: CommerceBench F12 uses the same event fields (store, listed price, differing
  attributes, final buy) — track under N7, not required to merge C1–C6.

## 13. Decisions for Kevin

| # | Question | Recommendation |
|---|---|---|
| D1 | Quote **after** select (listed prices on compare) vs quote all options first (exact totals on every tile)? | **After select** — Crossmint quotes are ~1 min each; listed prices match "compare then buy" |
| D2 | Minimum options: allow 2, or always require 3? | **Allow 2** with a note; 1 skips the card |
| D3 | Soft-exclude `page_blocked` merchants (adidas-style) from the slate, or show them with a warning chip? | Prefer readable peers; show blocked only if needed to fill 3, with "page blocked" honesty |
| D4 | Image strategy: hotlink https vs same-origin proxy? | **Hotlink first**; proxy if breakage/privacy bites |
| D5 | Should compare run for sandbox Uniqlo too, or live/real-store only? | **Live/real-store only** for v1 |
| D6 | Select continues the same agent turn (tool return) vs ends the turn and waits for a new user message? | **Same turn** via tool return (like Confirm on address) — faster |
| D7 | Build toward F12 Compare this cycle? | **Shape events for F12**; defer generator (N7 / D9 in NEXT.md) |

## 14. Risks

| Risk | Mitigation |
|---|---|
| Slate is four near-identical socks | Prompt diversity; de-dupe by `offer_id` / merchant; summary must state tradeoffs |
| Hotlinked images break or track | Placeholder fallback; `referrerpolicy`; D4 proxy follow-up |
| Agent skips compare | Prompt + smoke; later eval |
| Mutex / ordering bugs with a third card kind | Copy address-card patterns; #134 clock + bus order tests |
| Scope creep into full shop UI | G1–G4 only; no separate page |

## 15. Files to touch (implementation map)

| Area | Paths |
|---|---|
| Session / tools | `src/steward/console/chat.py` (`propose_options`, pending kind `"options"`, prompts) |
| HTTP | `src/steward/console/server.py` (select endpoint or `chat_reply` extension) |
| UI | `src/steward/console/index.html` (`optionsCard`, CSS, `drawThread`, `eventLine`, `TOOL_LABEL`, `buildItems`) |
| Shopping data | `src/steward/shopping/models.py`, `live/models.py`, `live/search.py`, `live/serper.py`, `live/searchapi.py`, `live/pages.py` |
| Tests | `tests/test_chat.py`, `tests/test_console.py`, `tests/test_shopping_*.py` |
| Related prior art | Address card #135; chat order #134; live shopping S6 |

---

Comments on the PR for this doc. Implementation starts only after C0 decisions (especially D1
and D6).
