# SalesAssist architecture and contract (13 Dec 2026)

Read this first. `docs/staff-app-api.md` still defines login, analytics and visit shapes; where the two differ, THIS file wins.
Product rules (../CLAUDE.md): voice first; never say SalesAssist replaces reps; prices, stock, offers and directions come only from
systems and code, never from the model; no invented numbers; plain short wording.

## 1. Two kinds of things
1. **Mock external systems** (`app/systems/`): catalogue, inventory, promotions, orders/billing. In a real store these belong to other
   teams. Here they are mocked with HARDCODED data (JSON in `app/systems/mock_data/`), in the structure standard retail systems use,
   behind small interfaces so a real system can replace each one. No admin screens, no CRUD for staff, no thought about maintenance.
   Only the transactional state changes (stock holds, sales, orders).
2. **Our product** (`app/services/`): displays and the floor map (planogram), the knowledge base, the team and roles, help requests,
   visits and analytics, the audit log. Everything here is a finished product with FULL CRUD in the staff web app AND in the staff agent,
   both calling the same service functions. Managers authenticate first (Google sign-in in the web app; a one-time code for the agent).

The shopper voice agent (`app/agent.py`, tools in `app/store/tools.py`) calls the mock systems and our services in process.
The staff agent (`staff/app/agent.py`, tools in `app/store/staff_tools.py`) calls our services and, for systems, the same functions.

## 2. Folders and owners (a helper edits ONLY its own files)
| Path | Owner |
|---|---|
| `app/store/docstore.py` (data layer), `app/services/common.py`, `app/services/audit.py`, `app/auth.py` stub | lead (done; SV1 replaces auth.py body, same names) |
| `app/systems/catalog.py`, `inventory.py`, `mock_data/catalog.json`, `mock_data/inventory.json`, `scripts/build_mock_systems.py` | S1 |
| `app/systems/promotions.py`, `orders.py`, `mock_data/promotions.json`, `app/systems/__init__.py` (add `get_systems()`) | S2 |
| `app/auth.py`, `app/services/team.py`, `help_requests.py`, `visits.py`, `analytics.py`, `app/api/auth_routes.py`, `app/api/core.py`, the voice hook in `app/fast_api_app.py` | SV1 |
| `app/services/planogram.py`, `knowledge.py`, `app/services/mock_data/*`, `app/api/admin.py`, `scripts/sync_knowledge.py` | SV2 |
| `app/static/staff/index.html`, `app.js`, `staff.css`, `pages/requests.js, orders.js, products.js, dashboard.js, visits.js` | F1 |
| `app/static/staff/pages/displays.js, knowledge.js, team.js, audit.js, assistant.js, settings.js`, `pages.css` | F2 |
| `app/store/tools.py`, `app/agent.py`, `app/mcp_server.py`, shopper prompt, shopper tests (phase 2) | AG1 |
| `app/store/staff_tools.py`, `staff/app/agent.py`, `app/api/assistant.py`, staff agent deploy (phase 2) | AG2 |
| `app/store/repo.py`, `pricing.py`, `seed.json`, `knowledge.py` (old) | legacy: left alone until the end; the lead deletes them |
| `app/store/routing.py` | pure functions, reused (read only) |
Do not edit pyproject.toml or uv.lock (the lead already added tzdata, itsdangerous, requests; ask the lead for anything else).
Routers are exposed as `router` objects; the lead wires them in `app/fast_api_app.py` (SV1 only adds the voice visit hook there).

## 3. Data layer
`from app.store.docstore import get_docstore` -> `await store.get/set/update/delete/list/delete_where/modify` (read the file; it is short).
Tests: `use_memory_docstore()` at the start of a test (fixture), `reset_docstore()` after. Firestore rules: no nested arrays (store
arrays of objects, or a flat `[x, y]`, or JSON text), document ids without `/`. Only the first filter goes to Firestore (no indexes needed).
Collections: `displays/{id}`, `config/floor_map` (`{"json": "<map JSON>"}`), `kb_docs/{id}`, `staff/{email}`, `requests/{id}`,
`visits/{session_id}`, `events/{id}` (types `conversation` and `outcome`, as today), `audit/{id}`, `agent_codes/{sha256 of code}`,
`sys_stock/{sku}` and `sys_orders/{order_id}` (mock systems' mutable state). Seeding: each module has `ensure_seeded()` (idempotent,
safe to call at every start) that writes its hardcoded start data when its collection is empty.

All service functions are `async`. Writes take `actor: Actor` (see `app/services/common.py`), call `require_role` themselves,
record an audit entry, and raise `ServiceError(code, message)`. Reads need no actor.

## 4. Mock external systems: `from app.systems import get_systems` -> `.catalog .inventory .promotions .orders`
Standard structures, hardcoded values, deterministic (seeded random where data is generated). Dates inside the data are offsets from
today (so "arriving in 3 days" is always in the future). The store is "Demo Store 12" (store code STORE-12), warehouse DC-HYD-01.

**catalog** (PIM): `await list_products(category="", q="")`, `get_product(sku)`, `categories()`. Product: `sku, gtin (13 digits, valid check digit),
name, brand, category, family, hsn_code (string), gst_rate_pct (18), mrp_inr, price_inr (selling price, GST inclusive), ram_gb, storage_gb,
use_cases[], specs{}, spec_source, active`. Same field names as the old seed products.

**inventory** (WMS/ERP): `await get_stock(sku)` returns
`{sku, locations:[{location:"STORE-12-FLOOR", name, type:"sales_floor|backroom|warehouse", on_hand}, ...], reserved, available_to_promise,
inbound:[{po_number, supplier, qty, status:"ordered|in_transit", expected_date:"YYYY-MM-DD", destination}], next_arrival:{date,qty}|None, reorder_point}`.
`available_to_promise` = floor + backroom - active holds, never below 0 (the warehouse is NOT counted; the agent may say stock can be
brought from the warehouse and when). Also `get_stock_many(skus)`, `reserve(sku, qty, ref, ttl_seconds=7200)` (idempotent per
(ref, sku); returns None when not enough), `release(ref)`, `commit(ref)` (sale done: on_hand falls, floor first), `list_purchase_orders(status="")`.
Original 7 demo SKUs: floor on_hand = old `shelf`, backroom = old `stockroom`, inbound qty total = old `incoming` (one or two PO lines).

**promotions**: `await offers_for(sku, bank="")` returns the SAME shape the old `get_offers` returned
(`list_price_inr, cards:[{bank, discount_inr, effective_price_inr, offer, no_cost_emi:[{months, monthly_inr}]}]` sorted by effective price)
plus on each card `terms` (text), `valid_till` (date), `campaign_id`. `await quote(lines, payment=None, on_date=None)` with lines
`[{sku, qty}]`, payment `{bank, instrument}` returns
`{lines:[{sku,name,qty,unit_price_inr,mrp_inr,line_total_inr}], subtotal_inr, discounts:[{campaign_id,title,bank,amount_inr}], discount_inr,
total_inr, gst:{rate_pct,taxable_value_inr,cgst_inr,sgst_inr,total_gst_inr}, emi:[{bank,months,monthly_inr,no_cost}], currency:"INR"}`.
Rules: one bank campaign per transaction (the best for the shopper); a campaign applies to eligible lines; min_spend is checked on the
eligible subtotal; the cap is per transaction; campaigns outside valid_from/valid_till never apply; EMI needs the payable amount to reach
the scheme minimum; no-cost EMI monthly = ceil(total / months). Campaign fields: `id, title (starts with the bank name), bank, type flat|percent,
value, cap, min_spend, categories[], skus[] (optional), instruments[], valid_from_days_ago, valid_till_days_ahead, terms, status`.
EMI scheme fields: `bank, months[], min_spend, no_cost, processing_fee_inr, instrument, terms`. Include one expired and one future campaign
as proof that dates are honoured. Also `list_campaigns(active_only=True)`.

**orders** (POS/OMS): `await create_checkout(lines, payment=None, channel="voice", display_id="", session_id="", customer=None)` holds the stock
(all lines or none; `ServiceError("conflict")` when short), quotes, and creates an order `{order_id:"ORD-xxxxxxxx", checkout_code:"SA-XXXX"
(4 letters/digits from an unambiguous alphabet, unique), status:"pending_payment|paid|cancelled|expired", channel, display_id, session_id,
created_at, expires_at (+2 hours), lines, discounts, subtotal_inr, discount_inr, total_inr, gst, emi, payment:{bank,instrument}|None,
paid:{method,at,ref}|None, cancelled:{reason,at}|None, customer:{name?}|None}`. Also `get_order(ref)` (order id or checkout code,
case-insensitive; expires overdue orders lazily), `list_orders(status="", q="", since=None, until=None, limit=100, offset=0) -> {total, orders}`,
`mark_paid(order_id, method, actor)` ("card|upi|cash"; commits stock), `cancel_order(order_id, reason, actor)` (releases stock),
`expire_due()`. Payment is taken ONLY at the billing counter by a rep (`mark_paid`); the shopper gets the code.
Writes by staff (`mark_paid`, `cancel_order`) need a rep or manager actor and are audited; shopper-created checkouts use the system actor.

## 5. Our services (`app/services/`): FULL CRUD, role enforced inside
**planogram**: displays and the floor map. Display `{id, name, sku|None, cell:[x,y], facing:"N|E|S|W", zone, status:"active|retired", created_at, updated_at, updated_by}`.
`list_displays(include_retired=False)`, `get_display(id)`, `display_for_sku(sku)`, `check_placement(display_id|None, cell, facing, sku) -> {ok, problems[]}`,
`create_display(data, actor)` (id optional: next free number), `update_display(id, patch, actor)` (name, sku or None, cell, facing, zone),
`retire_display(id, actor)`, `restore_display(id, actor)` (retire is the delete; a retired display's QR shows "not available"),
`get_floor_map()` / `update_floor_map(map, actor)` (`{width,height,walls:[[[x,y],[x,y]]],zones:[{name,x1,y1,x2,y2}]}`; rejected when an active display would
become invalid), `directions(from_id, to_id)` (uses `app/store/routing.py`), `ensure_seeded()`. Writes need role manager. Validation: ids are 1 to 3 digits,
cells unique and inside the floor, the side the display faces is open, every active display reachable from every other, the SKU exists in the catalogue
and is on at most one active display. Changes are live at once for directions, QR pages and the shopper agent. Seed: `app/services/mock_data/planogram.json`.
**knowledge**: documents `{id, title, kind:"policy|faq|guide|spec_sheet|other", body (plain text or markdown, max 100 KB), updated_at, updated_by, index_status:"pending|indexed|error", index_error}`.
`list_docs(kind="", q="")`, `get_doc(id)`, `create_doc(title, kind, body, actor)`, `update_doc(id, patch, actor)`, `delete_doc(id, actor)`, `reindex_all(actor)`,
`search(query, max_results=4) -> {"status":"ok","results":[{"title","doc_id","kind","snippet"}]}`. Create, update and delete also sync that one document to the
Gemini Enterprise (Discovery Engine) data store `salesassist-knowledge` (env KNOWLEDGE_DATA_STORE; Documents API over REST with google-auth, document id = doc id,
text body as an HTML or text document) and set `index_status`; sync errors never lose the document. Without KNOWLEDGE_DATA_STORE (local, tests) `search` is a keyword
search over `kb_docs`. Writes need manager. Seed docs (kind policy/faq/guide/spec_sheet, one spec sheet per catalogue product generated from the catalogue,
store policy, a few short generic buying guides and FAQs). NO offer documents: offers come from promotions only.
**team** (`staff/{email}`): `list_people()`, `get_person(email)`, `upsert_person(email, data, actor)`, `deactivate_person(email, actor)`, `role_of(email)`
(BOOTSTRAP_MANAGERS always managers), `touch_login(email)`, `issue_agent_code(actor)` -> `{code (6 digits), expires_at (+10 min)}` stored hashed,
`redeem_agent_code(code)` -> Actor with via "agent" or None (single use). Person: `{email, name, role:"rep|manager", active, last_login, added_by}`.
**help_requests** (`requests/{id}`): `create(display_id, session_id, reason, brief, actor)`, `get(id)`, `list_requests(status="", display="", since=None, until=None, limit=100)`,
`accept(id, actor)`, `resolve(id, note, actor)`, `reopen(id, actor)`, `update(id, patch, actor)`, `delete(id, actor)` (manager), `add_note(id, text, actor)`.
Request: `{id, display_id, session_id, reason, brief, status:"open|accepted|resolved|cancelled", rep_email, rep_name, notes:[{at,by,text}], created_at, accepted_at, resolved_at}`.
**visits + analytics** (SV1): as in `docs/staff-app-api.md`; `list_visits`, `activity(range...)`, `summary_text(...)`, `purge_visits(before=None, actor)`.
Analytics also counts orders (checkouts started, paid, value) from `sys_orders` and rep requests from `requests`; keep field names from the contract
and ADD `orders: {started, paid, value_paid_inr}` to `totals`, and per-day `orders`.
**audit**: already written (`record`, `list_entries`).

## 6. REST (staff web app), all under `/staff/api`, JSON, cookie auth, header `X-Requested-With: sa` on writes
Auth, me, team, analytics (`activity`, `visits`, `summary`) as in `docs/staff-app-api.md`. Role in brackets: [staff] = rep or manager, [mgr] = manager.
- Requests [staff read, accept/resolve/reopen/note; mgr delete]: `GET /requests?status=&display=&range=&limit=`, `POST /requests` (manual), `GET/PUT /requests/{id}`,
  `POST /requests/{id}/accept|resolve|reopen|notes`, `DELETE /requests/{id}`.
- Products [staff]: `GET /products?q=&category=&limit=` -> `{categories, products:[{sku,name,brand,category,price_inr,mrp_inr,gst_rate_pct,on_display,available_to_promise,on_floor,in_backroom,in_warehouse,next_arrival}]}`;
  `GET /products/{sku}` -> product + full `get_stock` + `offers_for` + the display it is on.
- Orders [staff]: `GET /orders?status=&q=&limit=&offset=`, `GET /orders/{code_or_id}`, `POST /orders` (rep starts a checkout for a shopper: lines, bank),
  `POST /orders/{id}/mark-paid` `{method}`, `POST /orders/{id}/cancel` `{reason}`.
- Displays [staff read; mgr write]: `GET /displays?include_retired=`, `POST /displays`, `PUT /displays/{id}`, `DELETE /displays/{id}` (retire), `POST /displays/{id}/restore`,
  `POST /displays/check` (check_placement), `GET /map`, `PUT /map`. Display responses add `product` (name), `qr_url`.
- Knowledge [mgr; read also staff]: `GET /knowledge?kind=&q=`, `GET /knowledge/{id}`, `POST /knowledge`, `POST /knowledge/upload` (multipart .txt .md .html, max 1 MB),
  `PUT /knowledge/{id}`, `DELETE /knowledge/{id}`, `POST /knowledge/reindex`, `GET /knowledge/search?q=`.
- Audit [mgr]: `GET /audit?range=&entity=&actor=&limit=&offset=`.
- Agent: `POST /agent-code` [staff] -> `{code, expires_at}`; `POST /assistant` [staff] `{message, session_id?}` -> `{reply, session_id, actions:[{tool, summary}]}` (AG2).
- Settings and data tools [mgr]: `GET /settings` -> `{store:{name,code,tz}, google_signin_configured, knowledge:{docs,indexed,pending,error}, counts:{displays,products,requests,orders,visits}}`;
  `POST /data/purge-visits` `{before:"YYYY-MM-DD"|null, all:false}`; `POST /data/reset-demo` `{confirm:"RESET"}` (clears orders, requests, visits, events, holds and restores start stock; keeps displays, knowledge, team).
Errors: `ServiceError` -> 404 not_found, 422 invalid (with `details`), 409 conflict, 403 forbidden, as `{"detail": message, "problems": [...]}`.
Public (no login): `/d/{id}` shopper page, `/ws/{id}`, `/qr` and `/qr/{id}.svg`, `/health`, `/staff` (the app shell), `/mcp/` (X-Staff-Key).

## 7. Agents
**Shopper tools** (`app/store/tools.py`, AG1; all use systems and services, results keep `status, retryable, message`): `search_products(category, max_price_inr, use_case, min_ram_gb, brand)`
(category aliases like "mobile", "fridge", "air conditioner", "washing machine"; ranks the best match under the budget first; results carry stock and the display),
`get_product_details(sku)`, `check_stock(sku)` (floor, backroom, warehouse, ready now, and the next arrival WITH a date), `get_offers(sku, bank)` (from promotions, with terms and validity),
`start_checkout(items:[{sku,qty}], bank, customer_confirmed)` (replaces `reserve_product`: needs a clear yes; holds stock; gives the code, total with GST, and says pay at the billing counter),
`check_order(code)`, `get_directions(display_id)` (planogram), `call_rep(reason, brief)` (help_requests), `record_outcome(...)`, `search_store_knowledge(query)` (knowledge service).
**Staff tools** (`app/store/staff_tools.py`, AG2): `authenticate_staff(code)` first (stores `staff_email, staff_role, staff_name, auth_until` in session state; 8 hours; the role is re-read from the team service on EVERY
write), then tools for everything in section 6 with the same permissions, built on the services with `actor = {email, name, role, via:"agent"}`: help requests (list, accept, resolve, add note, delete),
products and stock, offers, orders (find, mark paid, cancel, start), displays (list, check placement, create, update incl. move and set product, retire, restore), floor map (get, update),
knowledge (list, read, search, create, update, delete, reindex), team (list, add or change, deactivate), activity and visits (with date ranges), audit log, summary. Destructive tools
(delete, retire, deactivate, mark paid, cancel, reset) take `confirmed: bool` and refuse until the user has said yes in chat. Without authentication every tool answers
"Please sign in first: open the staff app, choose Connect assistant, and tell me the code." The embedded assistant (`POST /staff/api/assistant`) sets the state from the signed in user (no code).
The staff agent runs on Agent Runtime (`staff/`); `deploy_staff.sh` copies `app/store`, `app/systems`, `app/services` into `staff/app/`.

## 8. Screens (`app/static/staff/`)
Single page app, plain ES modules, no framework or build step. `index.html` + `app.js` + `staff.css` (F1) load pages on demand with `import("/static/staff/pages/<name>.js")`;
a missing page shows "This page is not available yet". Each page is `export default { title, roles:["rep","manager"], async render(container, ctx), destroy() }`.
`ctx = { api(path, {method, body, form}), me:{email,name,role}, navigate(hash), el(tag, text, className), fmt:{rupees(n), duration(sec), dateTime(epoch), date(epoch)}, toast(message, kind), confirm(message) -> Promise<boolean>, openDialog(titleText, contentNode, buttons) }`.
`api` calls `/staff/api` + path, sends the CSRF header, returns parsed JSON, throws `Error` with `.status` and `.problems` on errors; a 401 returns to sign in.
Routes: requests, orders, products (staff); dashboard, visits, displays, knowledge, team, audit, settings (manager); assistant (staff). Pages: F1 = requests, orders, products, dashboard, visits; F2 = displays,
knowledge, team, audit, assistant, settings. Use textContent, never innerHTML with data.

## 9. Demo compatibility (must not change)
Displays 34 (CB-ASTER14-8 at [2,1] facing S), 28 (LT-VOLT-G15 at [4,1] S), 12 (TV-NIMBUS-55 at [2,5] N); the wall [[0,4],[5,4]] stays; existing SKUs, names and prices stay;
HDFC on CB-ASTER14-8 = 34,990 with 6-month EMI 5,832; CB-ASTER14-16 under HDFC = 39,990 (EMI 13,330 / 6,665 / 4,444 for 3, 6, 9 months); the demo offers `hdfc-laptop`, `icici-all`, `sbi-tv`
and the HDFC and ICICI EMI plans keep their rules. New data may add other banks and categories but must not make a demo SKU cheaper than the above.

## 10. Rules for everyone
Tests with pytest (async tests run without markers) in `tests/unit/`; run only your own tests plus the suite at the end of your work (`uv run pytest -q`); `uv run ruff check <your files>`.
Run commands on the laptop with the PowerShell tool in `E:\work\buildwithgemini\app` (`$env:PYTHONIOENCODING='utf-8'`; calls time out at about 140 s; start long runs detached).
No git commit/push, no deploy, no gcloud or Firestore writes, never print secrets. Plain short English in all texts, no emojis. If `uv run` fails because another helper just changed the environment, wait 20 s and retry once.
If the contract is unclear, choose the simplest reading, write it in your report, and keep going.
