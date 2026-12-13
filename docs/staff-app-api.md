# Staff web app: contract between backend and screens

The staff app replaces the key-based /rep and /manager pages. It is a web app at `/staff`
with Sign in with Google and two roles. Shoppers still use `/d/{display}` and `/ws/...` unchanged.

## Roles
- `rep` (sales): sees help requests, accepts them, looks up products and stock.
- `manager`: everything a rep can, plus analytics (date range), visits, the Gemini summary and the Team page.
Role checks happen on the server for every endpoint. A removed or deactivated person loses access on the next request
(the role is read from Firestore each time, not trusted from the cookie).

## Login
- `GET  /staff/api/config` (public) -> `{"google_client_id": "...", "dev_login": false}`
- `POST /staff/api/login` body `{"credential": "<Google ID token>"}`. The server verifies the token (audience = GOOGLE_CLIENT_ID,
  email_verified true), looks the email up in Firestore `staff/{email}` (lower case), or in env BOOTSTRAP_MANAGERS
  (comma separated emails, always managers). On success it sets cookie `sa_staff` (signed with SESSION_SECRET, HttpOnly, SameSite=Lax,
  Secure on https, 8 hours) and returns `{"email","name","role","picture"}`.
  Unknown or inactive email: 403 `{"detail":"not_authorised","email":"x@y.com"}` (the screen says: ask a manager to add you).
- `GET  /staff/api/me` -> same object as login, or 401.
- `POST /staff/api/logout` -> clears the cookie.
- Dev login: when env STAFF_DEV_EMAIL is set and the app is NOT on Cloud Run (no K_SERVICE), every request is treated as that
  person (role from BOOTSTRAP_MANAGERS, else STAFF_DEV_ROLE, default manager) and `config.dev_login` is true.
- Every POST/PUT/DELETE must send header `X-Requested-With: sa` (simple CSRF guard); the screens always send it.
- Errors are JSON `{"detail": "..."}`: 401 not signed in, 403 wrong role, 404, 422.

## Rep and manager endpoints
- `GET  /staff/api/requests?include_accepted=true` -> `{"requests":[{"id","display","reason","brief","status":"open|accepted","rep","minutes_ago","created_at"}]}` newest first
- `POST /staff/api/requests/{id}/accept` -> `{"status":"ok","rep":"<signed in name>","state":"accepted"}` (the rep name is the signed in person, not typed)
- `GET  /staff/api/products?q=&category=&limit=50` -> `{"categories":["laptop",...],"products":[{"sku","name","brand","category","price_inr","mrp_inr","on_display":"34|null","available_now","on_shelf","in_stockroom","incoming"}]}`
  (q matches name, brand and sku, case-insensitive)

## Manager endpoints
Date range parameters, used by the three endpoints below: `range=today|7d|30d|90d|all|custom`, and for custom `from=YYYY-MM-DD&to=YYYY-MM-DD`
(inclusive), optional `display=34`. Days are in the store time zone `STORE_TZ` (default Asia/Kolkata). `today` = store midnight until now,
`7d` = the last 7 days including today. There is no fixed 24 hour window anywhere.

- `GET /staff/api/activity?...` -> 
```
{"range":{"preset":"7d","from":"2026-12-07","to":"2026-12-13","tz":"Asia/Kolkata","display":""},
 "totals":{"shoppers":0,"visits":0,"conversations":0,"reservations":0,"rep_requests":0,"rep_requests_waiting":0,
           "avg_visit_seconds":0,"total_seconds":0,"estimated_ai_cost_inr":0.0,"repeat_shoppers":0},
 "days":[{"date":"2026-12-07","visits":0,"conversations":0,"reservations":0,"rep_requests":0,"seconds":0}],   // every day in the range, zeros included
 "hours":[0,0,...],                                                                                     // 24 numbers: visits by hour of day
 "displays":[{"display":"34","product":"Aster Chromebook 14 (8 GB, 128 GB)","visits":0,"seconds":0,"avg_seconds":0,"reservations":0,"rep_requests":0}],  // busiest first
 "outcomes":{"bought_or_reserved":0,"will_think":0,"left_without_buying":0,"handed_to_rep":0},
 "reasons":[{"reason":"too costly","count":3}],        // not-bought reasons, lower case, top 15
 "wanted":[{"wanted":"gaming laptop","count":2}]}      // top 10
```
  "visit" = one shopper session (one `session_id`); "conversation" = one voice connection (a visit can have several);
  "shoppers" = distinct user ids; "repeat_shoppers" = user ids seen on more than one store day in the range.
- `GET /staff/api/visits?...&outcome=&limit=100&offset=0` -> `{"total":0,"visits":[{"session_id","shopper":"u-1a2b3c","started_at":0,"last_seen_at":0,"seconds":0,
  "displays":[{"display","product","seconds","started_at"}],"conversations":0,"user_turns":0,"tools":{"search_products":2},"products_viewed":["SKU"],
  "reserved":false,"rep_requested":false,"outcome":"will_think|null","wanted":"","reason":"","cost_inr":0.0}]}` newest first
- `POST /staff/api/summary` body `{"range":"7d","from":"","to":"","display":""}` -> `{"summary":"text"}` (Gemini, from the same numbers, no invented figures)
- Team: `GET /staff/api/team` -> `{"people":[{"email","name","role","active","last_login","added_by"}]}`;
  `PUT /staff/api/team/{email}` body `{"role":"rep|manager","name":"","active":true}` adds or updates;
  `DELETE /staff/api/team/{email}` deactivates. Rules: you cannot demote or deactivate yourself, and emails in BOOTSTRAP_MANAGERS cannot be changed.

## Stored visits (written by the shopper server, no model involved)
Firestore `visits/{session_id}`: `session_id, uid, first_seen, last_seen, total_seconds, conversations, cost_inr` and `stints`
(max 50): `[{"display_id","started_at","ended_at","seconds","user_turns","agent_turns","tools":{name:count},"skus":[...]}]`.
One stint is one WebSocket connection on one display. It is written when the connection closes (also on errors and the 10 minute cap),
and merged into the same document with a transaction. `tools` and `skus` come from the function calls seen in the live events.
Outcome, reason, rep request and reservation can be joined by session_id from `events`, `tasks` and `reservations` when listing.
`events` stay as they are. Listing must not be capped at 200 items: query by time range.

## Who edits what
- Backend: app/auth.py, app/visits.py (new), app/backoffice.py, app/store/repo.py (MemoryRepo and FirestoreRepo both), app/store/staff_tools.py,
  the hook in app/fast_api_app.py, tests, pyproject.toml, .env.example, scripts/deploy.sh, README.
  `/rep` and `/manager` redirect to `/staff`. `/mcp/` keeps the X-Staff-Key header (for the staff agent). `/qr` stays public.
  `staff_tools.get_store_activity(display_id, hours)` must keep working (the staff agent uses it) and may gain optional since/until.
- Screens: app/static/staff/ only (index.html, staff.js, staff.css, and more files if needed). No external scripts except
  `https://accounts.google.com/gsi/client`. No frameworks, no build step. Draw charts as inline SVG.
