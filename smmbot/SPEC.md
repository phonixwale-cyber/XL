# SPEC — White-label SMM Panel Telegram Bot (smmfree.com reseller)

> Read this entire spec before writing any code. Keep a copy in the repo root as `SPEC.md` and re-read the relevant section before each phase.

## 0. Your role and the quality bar

You are a senior Python engineer. Build a complete, production-ready Telegram bot that resells SMM services from **smmfree.com** through its API. It adds **my own profit margin**, accepts **crypto deposits through my own non-custodial payment system that credits balances automatically**, and includes a **customer support desk** and an **owner/admin panel with full user data**.

Non-negotiable rules:
1. Ship complete, working code. No TODOs, stubs, `pass` placeholders, mock-only code paths or "implement later". Every command, menu and button must be wired up and working.
2. Every feature is proven by automated tests. `ruff`, `mypy` and `pytest` must all pass with zero errors before you say you're done.
3. Never invent API fields or endpoints. Where docs are incomplete (section 3), code defensively and verify against the live API when keys are available.
4. Build in the phases of section 15. Run the full test suite at the end of every phase and fix everything before moving on.
5. If something is ambiguous, choose the safest reasonable option, record it in `DECISIONS.md`, and keep going. Only stop to ask me if a missing credential blocks progress.
6. Secrets live only in `.env` (git-ignored). Never print or log them.

## 1. My settings (defaults; change before building if needed)

| Setting | Value |
|---|---|
| Shop currency (what customers see and pay) | USD (supported: USD or INR) |
| Default profit margin | 50% (editable in the bot) |
| Crypto networks | USDT-TRC20, USDT-BEP20, TON |
| Minimum deposit / invoice lifetime | 1 USD / 30 minutes |
| Bot language | English (all texts in one locale file so more languages can be added) |
| Reporting time zone | Asia/Kolkata |
| Referral program | Off by default (owner can enable it and set a %) |

## 2. Tech stack

- Python 3.12, **aiogram 3.x** (latest stable), SQLAlchemy 2.x async + asyncpg, Alembic, PostgreSQL 16, Redis 7 (FSM storage, locks, throttling), httpx (async), pydantic-settings, qrcode[pil].
- Tests: pytest, pytest-asyncio, respx (HTTP mocking), a mocked aiogram Bot session for handler tests.
- Tooling: ruff, mypy (sensible config, zero errors), Makefile.
- Runtime: long polling (no domain or SSL needed). Docker + docker-compose (bot, postgres, redis, backup).
- Pin exact dependency versions. Use `Decimal` for all money, never float.

## 3. Provider API: smmfree.com (facts from https://smmfree.com/api; verify live)

- Endpoint: `POST https://smmfree.com/api/v2`, body `application/x-www-form-urlencoded`. The API key goes in the **form body** as `key`. A key in the URL is rejected.
- Documented actions:
  - `action=services` returns service id, name, rate (per 1000), min, max. Fields such as `type`, `category`, `refill`, `cancel`, `description` are **not documented**: parse them if present, never require them.
  - `action=add` + `service`, `link`, `quantity` returns `{"order": 84291}`.
  - `action=status` + `order` returns `{"charge": "42.50", "start_count": "1284", "status": "In progress", "remains": "310", "currency": "INR"}`.
  - `action=balance` returns balance and currency (expected INR).
- **Not available via the API:** multi-status, refill, cancel. smmfree handles refill/cancel through its own support tickets. So: poll status one order at a time, and turn my customers' refill/cancel requests into tickets in MY support desk (section 9) that staff handle manually on smmfree.
- Errors come back as **HTTP 200 with an `error` field**. Known messages: `Incorrect request`, `Invalid API key`, `Not enough funds`, `Incorrect service ID`, `Incorrect quantity`, `Incorrect link`, `Too many requests`. Rejected orders don't deduct provider balance. Also handle non-JSON/HTML bodies, 5xx responses and timeouts.
- Rate-limit guidance from the docs: limits are per account; poll each active order at most about once a minute; cache the services list for at least 1 hour; submit orders one after another, never in parallel bursts; on `Too many requests`, back off a few seconds and retry.
- Numbers may arrive as strings. Parse to Decimal/int defensively; treat empty values as null.
- Status strings: match case-insensitively; accept `Pending`, `Processing`, `In progress`, `Completed`, `Partial`, `Canceled` and `Cancelled`. Unknown statuses are non-terminal: log them, and alert staff if an order stays unknown for 3 days.
- If `category` is missing, derive platform and category from the service name (Instagram, YouTube, TikTok, Telegram, Facebook, X/Twitter, Spotify, ...). Anything unrecognized goes to "Other". The owner can remap.
- Services whose `type` is present and isn't `Default` (custom comments, packages, drip-feed, ...) need parameters the docs don't cover. Import them disabled and hidden from customers.
- **First task once `SMMFREE_API_KEY` is set:** write `scripts/probe_provider.py`. It calls `balance` and `services`, prints the currency, service count, every field name seen and the type/category distribution, and saves redacted samples to `tests/fixtures/`. Adapt the parser to the real response.

## 4. Architecture

Keep business logic independent of Telegram so it can be tested:

```
app/
  main.py            # startup, workers, graceful shutdown on SIGTERM
  config.py          # pydantic-settings; clear error message for each missing/invalid env var
  db/                # models, session, repositories; alembic/ migrations
  provider/          # smmfree async client: timeouts, error mapping, backoff
  services/          # pricing, fx, catalog, orders, wallet (ledger), support, referrals, settings, stats
  payments/          # base interface, trc20, bep20, ton, matcher, rates, invoices
  bot/               # routers (user / support / admin), keyboards, CallbackData factories,
                     # middlewares, filters, texts/en.py, utils
  workers/           # order_submitter, status_poller, service_sync, payment_watchers,
                     # invoice_expiry, fx_updater, ticket_autoclose, daily_report, heartbeat
tests/  scripts/  docker/
```

The payments module uses a provider interface, so another network or gateway can be added later without touching the rest of the code.

## 5. Data model (PostgreSQL; money = NUMERIC(18,6))

- **users**: tg_id (unique), username, first/last name, language, balance, total_deposited, total_spent, role (user/support/admin/owner), is_banned + reason, bot_blocked, referrer_id, staff_notes, created_at, last_seen_at.
- **balance_ledger**: user, amount (±), balance_after, type (deposit, order_charge, refund, partial_refund, admin_credit, admin_debit, referral_bonus), reference, actor (staff member), comment, created_at. **Every balance change goes through one wallet service that writes this ledger. A user's balance must always equal their ledger sum.**
- **provider_services**: provider id (unique), raw name/type/category, rate (INR per 1000), min, max, refill/cancel flags, raw JSON, is_available, last_seen_at, rate_changed_at.
- **shop_services** (what customers see): internal id (the only id customers see), provider service FK, display name, description, platform, category, enabled, margin override %, custom min/max, sort order.
- **categories**: platform, name, display name, enabled, margin override %, sort order.
- **orders**: internal id, user, shop service, link, quantity, price_per_1000 and charge (snapshots), provider_order_id, provider charge (INR), FX rate used, cost, profit, status (queued, submitting, processing, completed, partial, canceled, failed, uncertain), start_count, remains, refunded_amount, next_check_at, last_error, timestamps.
- **invoices**: public code (e.g. `INV-7K3P9Q`), user, network, exact crypto amount, locked rate, credited value, pay address, comment (TON), status (pending, paid, expired, canceled), expires_at, reserved_until, paid transfer, timestamps.
- **chain_transfers**: network, tx id + sub-index (log index / lt), from, to, token contract, amount, block time, status (matched, unmatched, ignored, manually_credited), matched invoice, raw JSON. **Unique on (network, tx_id, sub_index).**
- **watcher_state**: per-network cursor (timestamp / block / lt) and last success time.
- **tickets**, **ticket_messages** (text, media type, file_id, is_staff, is_internal_note), **message_refs** (chat_id, message_id → ticket) for swipe-replies.
- **settings** (key → JSON) for everything editable from the bot; **broadcasts** (content, status, counters, resume cursor); **admin_audit_log** (who, action, before/after, time).

## 6. Pricing, margin and currency

- Provider rates are **INR per 1000**.
- `price_per_1000 = provider_rate × fx(INR→shop currency) × (1 + margin/100)`. Margin = service override, else category override, else global margin.
- The owner can also set a minimum price per 1000 and a minimum order charge.
- `charge = price_per_1000 × quantity / 1000`, **rounded up** to 2 decimals. Hard guard: if the charge is at or below provider cost (bad margin, FX glitch), block the order and alert the owner.
- FX: if the shop currency is INR, the rate is 1. For USD, auto-update USD/INR every 6 hours from a free source with at least one fallback (verify each works at build time). Persist the last good rate with its timestamp, and let the owner switch to a manual rate. Never price anything without a rate. Alert the owner if the rate is older than 48 hours.
- Crypto to shop currency: USDT = 1 USD. TON/USD comes from two independent price sources with fallback (some exchange APIs are geo-blocked depending on the server's location, so verify from the server) and is locked into the invoice when it's created. If no TON price is available, temporarily hide TON.
- At confirmation, recompute the price. If it changed since the user saw it, show the new total and ask again.
- Profit per order = charge − refunds − provider cost (the status `charge` when available, else rate × qty / 1000), at the stored FX rate.
- Owner tools: set global/category/service margins, preview "provider cost vs my price" for any service, reset all overrides.

## 7. Customer features

Customers use the bot in private chat only. In groups the bot only posts staff notifications and ignores messages.

- Commands: `/start`, `/menu`, `/new`, `/services`, `/balance`, `/deposit`, `/orders`, `/order <id>`, `/support`, `/help`, `/cancel` (aborts any flow from any state). Register them with `set_my_commands`; staff also get `/admin` through chat-scoped commands.
- Main menu (reply keyboard): 🛒 New Order · 💰 Add Funds · 👛 Balance · 📦 My Orders · 🎫 Support · 👤 Profile · ℹ️ Help. Menu buttons and `/cancel` must work from ANY state.
- `/start`: upsert the user, handle deep links (`ref_<id>`; `ticket_<id>` for staff only), show the owner-editable welcome text.
- Catalog: Platform → Category → Service, paginated (8 per page), with Back on every level, plus 🔍 search by keyword or service ID. Service card: name, price per 1000, min/max, refill/cancel info if known, description.
- Order flow (FSM): service → link (http/https URL, t.me link or @username; no spaces; max 500 chars) → quantity (integer within min/max) → confirmation card (total, balance after) → ✅ Confirm / ❌ Cancel.
  - Not enough balance: show the shortfall and an "Add Funds" button.
  - Confirm is **idempotent**: a double tap can never create two orders (consume a draft token atomically and remove the keyboard on the first tap).
  - On confirm, in ONE DB transaction: atomic debit (`UPDATE … SET balance = balance - :x WHERE id = :id AND balance >= :x RETURNING balance`), a ledger row, and an order row with status `queued`. The submitter worker then sends it to the provider.
- My Orders: paginated list with status emoji. Order detail (service, link, qty, charge, status, start count, remains, date) with 🔄 Refresh (rate-limited), ♻️ Request refill and ⛔ Request cancel (each opens a pre-filled support ticket).
- Balance/Profile: balance, total deposited/spent, order count, join date, last 10 deposits.
- Referral (when enabled): personal link `t.me/<bot>?start=ref_<id>`. The referrer earns the owner-set % of each deposit made by people they invited. No self-referral; the referrer is fixed at the user's first start.
- **White-label:** customers never see "smmfree", provider service IDs or provider order IDs.

## 8. Crypto payments: my own non-custodial system

Principles:
- Funds go straight to MY wallets. The server stores only **public addresses** from `.env` and never touches private keys or seed phrases. Addresses can't be changed from Telegram (this protects against a hijacked admin account).
- The README must tell me to use self-custody wallet addresses, not exchange deposit addresses (TON exchange deposits need their own memo).
- A network is enabled only if its address and required API key/RPC are set. Others are hidden.

Flow:
1. Add Funds → choose network → choose a preset ($5/$10/$25/$50/$100) or type an amount (≥ minimum) → invoice.
2. Invoice message: network, address and EXACT amount in monospace (tap to copy), a QR code (TON: a `ton://transfer` URI with amount and comment; USDT: the address only), expiry time, and a warning: "the amount that ARRIVES must match exactly; send on this network only". Buttons: ✅ I've paid (re-check now, rate-limited), ❌ Cancel, 🎫 Payment problem.
3. Matching:
   - **USDT-TRC20 / USDT-BEP20 (no memo), unique amount method:** invoice amount = requested amount + a random free cents offset (0.01–0.99; widen the range if all are taken), allocated under a per-network lock so no two invoices share an amount while reserved. Slots stay reserved until `expires_at + 15 min grace`, even if the invoice is canceled or expired. Credit the **full amount received**. A transfer matches only if all of these hold:
     - it goes to our address;
     - it's the official USDT contract: TRC20 `TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t` (6 decimals) or BEP20 `0x55d398326f99059fF775485246999027B3197955` (18 decimals). Read `decimals()` at startup and refuse to enable the network on a mismatch;
     - it's confirmed;
     - its amount exactly equals an invoice that isn't paid yet;
     - its time falls between invoice creation and `reserved_until`.
   - **TON (native TON only), comment method:** the invoice code is the required comment. Match on the comment (trimmed, case-insensitive) and credit the actual amount received × the locked rate. A payment with a valid comment is credited even after expiry, at the lower of the locked and current rates. A second payment to an already-paid code goes to the Unmatched queue. Normalize TON addresses (raw vs user-friendly forms) before comparing. Add a tap-to-pay button that uses an https wallet link, because Telegram buttons accept only http(s) and tg:// URLs (verify the current link format).
4. Crediting, in ONE transaction: insert the transfer (the unique key prevents double credit), mark the invoice paid, credit the balance with a ledger row, and add the referral bonus if enabled. Then notify the user (amount, new balance) and the staff log chat.
5. Anything that doesn't match (wrong amount, too late, missing comment) goes to the **Unmatched deposits** queue in the admin panel, with "Credit to user" (user ID/@username + amount) and "Ignore" buttons. A user's "Payment problem" button opens a ticket with the invoice and an optional tx hash. The bot verifies the hash on-chain and shows staff the result (our address? right asset? amount? time? already used?) with a one-tap approve. **Never auto-credit from a hash alone**: hashes are public, so anyone could claim someone else's payment.
6. Watchers run every 20–30 s while invoices are pending or reserved, and every 5 min otherwise. They persist cursors, use exponential backoff on 429/5xx, never crash the bot, and alert the owner if a watcher has failed for 15 minutes.
   - **TRC20:** TronGrid `GET https://api.trongrid.io/v1/accounts/{address}/transactions/trc20?only_to=true&only_confirmed=true&contract_address=<USDT>&limit=200&min_timestamp=<cursor>` (paginate with `fingerprint`), header `TRON-PRO-API-KEY`. Re-check the token contract on every row.
   - **BEP20:** do NOT use the BscScan API (deprecated) or Etherscan V2 (no free tier for BNB Chain). Use JSON-RPC `eth_getLogs` on the USDT contract with topic0 `0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef` and topic2 = our address (left-padded to 32 bytes), over small block ranges from a stored cursor, waiting `BSC_CONFIRMATIONS` blocks. `BSC_RPC_URLS` is a comma-separated list with failover.
   - **TON:** toncenter API with the `X-API-Key` header (without a key it's limited to 1 request per second). Read incoming transactions for our address, decode text comments, skip bounced and outgoing ones, and dedupe by hash.
7. Jobs: expire invoices. One pending invoice per user per network; creating a new one cancels the old one (its amount slot stays reserved).
8. Owner payments panel: enabled networks with read-only addresses, min deposit, invoice lifetime, recent deposits, unmatched queue, daily totals per network.

## 9. Customer support desk

- User side: 🎫 Support → New ticket → category (Order problem / Payment problem / Refill request / Cancel request / Other) → optional order ID or invoice code → message (text, photo or document) → "Ticket #123 created". My Tickets: list, open a thread, reply, close. At most 3 open tickets per user; rate-limited.
- Staff notifications go to `STAFF_CHAT_ID` (a group) with an "Open ticket" deep-link button. All staff work happens in the private chat with the bot. Throttle group messages (Telegram allows about 20 messages per minute per group).
- Staff ticket view: user card (ID, username, balance, orders, deposits), the linked order (including the provider order ID, for staff only) or invoice, and the full thread. Buttons: 💬 Reply, 📝 Internal note, 🙋 Assign to me, ✅ Close, ♻️ Reopen, 👤 User profile, ⚡ Quick replies (owner-managed canned answers).
- Staff can also swipe-reply to any ticket message the bot sent them, and the reply goes to that ticket.
- Queues: Unassigned / Mine / All open / Closed, paginated, showing ticket age. Tickets waiting on the user for 72 hours (configurable) auto-close with a notice.

## 10. Owner / admin panel (`/admin`)

Roles: **owner** (from `OWNER_IDS` in `.env`, can't be removed) can do everything. **admin** can do everything except manage staff; every balance edit by an admin also notifies the owners. **support** gets tickets plus a read-only user view. Check the role server-side in EVERY admin handler and callback, because callback data can be forged.

- 📊 Dashboard: users (total, new today/7d, active 7d), deposits (today/7d/30d/all), sales, provider cost, profit, orders by status, provider balance (INR + shop currency), open tickets, unmatched deposits, last service sync, FX rate and its age.
- 💹 Pricing: margins (global/category/service), floors, preview, FX mode/rate.
- 🧩 Services: sync now, browse/search, enable/disable services and categories, rename, edit descriptions, custom min/max (within provider limits), platform mapping, recent provider price changes. Services the provider removes are auto-disabled.
- 👥 Users (user data): search by ID, @username or order ID. Profile card with every user field and totals. Actions: add/deduct balance (amount + reason → ledger, audit log, user notification), ban/unban with a reason, view orders/deposits/tickets/ledger, message the user, staff notes. CSV exports (users, orders, deposits, ledger) sent as documents.
- 📦 Orders: search, full detail, force a status refresh, manual refund (full/partial), and resolving `uncertain` orders: "Placed → enter provider order ID" or "Not placed → refund".
- 💳 Payments (section 8) · 🎫 Support queues and quick replies.
- 📣 Broadcast: text or photo with an optional URL button → preview → confirm → background send at a safe rate (handle RetryAfter), live progress, final stats (sent / failed / blocked). It resumes after a restart.
- ⚙️ Settings: maintenance mode (only staff can use the bot), welcome/help/FAQ texts, referral on/off and %, low provider balance threshold, notification toggles. Owner only: add/remove admin and support staff by Telegram ID.
- 🧾 Audit log of every admin action; `/audit` checks every balance against the ledger.
- Owner alerts: low provider balance, `Invalid API key` / `Not enough funds`, watcher down, uncertain orders, error spikes (throttled), and a daily summary at 09:00 IST (new users, deposits, sales, profit).

## 11. Background workers (start with the bot, stop gracefully)

- **order_submitter**: takes one order at a time (`SELECT … FOR UPDATE SKIP LOCKED`), sets `submitting`, calls `add`.
  - Success → `processing` with the provider order id; first status check in 2 minutes.
  - An `error` reply → `failed`, full refund, and a clear message to the user. `Incorrect service ID` also disables the service and triggers a sync. `Not enough funds` / `Invalid API key` pause new orders (customers see "temporarily unavailable" and are not charged) and alert the owner.
  - `Too many requests` → back off and retry (the order wasn't placed, so retrying is safe).
  - The request never left (`httpx.ConnectError`, `ConnectTimeout`): keep it `queued` and retry with backoff for up to 30 minutes, then `failed` + refund.
  - The request may have been sent (`ReadTimeout`, `WriteTimeout`, `RemoteProtocolError`, dropped connection) → `uncertain`. **Do not retry**: the order may exist, and the API has no idempotency key. Alert staff. On startup, orders stuck in `submitting` become `uncertain`.
- **status_poller**: every 60 s, checks due orders one by one, backing off for long-running orders (up to every 15 min). Terminal transitions refund exactly once, guarded by the status change: Partial refunds `charge × remains / quantity` (rounded down to 2 decimals); Canceled refunds in full. Notify the user on completed, partial and canceled.
- **service_sync**: on startup and every 6 hours (never automatically more than once an hour).
- Also: payment watchers, invoice expiry, FX updater, ticket auto-close, daily report, heartbeat (for the Docker healthcheck), and a daily `pg_dump` backup (keep 7).

## 12. Reliability rules (most "bot doesn't work" bugs come from these)

- Startup self-check: config, DB, Redis, `getMe`, provider balance, enabled networks, FX. DM the owners a short status report. A failing dependency disables only its own feature, never the whole bot (e.g. TronGrid down → TRC20 deposits paused with a notice; bad provider key → ordering paused, deposits and support still work).
- Global error handler: log the traceback, notify `LOG_CHAT_ID` (throttled), and send the user a friendly message. The polling loop must never die.
- Always answer callback queries. Ignore "query is too old" and "message is not modified". If editing a message fails (photo message, too old), send a new one.
- Use `parse_mode=HTML` everywhere and escape all user-supplied text (names, links, ticket messages).
- Telegram limits: 4096 chars per message (split longer text), 1024 per caption, 64 bytes of callback_data, about 30 messages per second overall.
- `TelegramForbiddenError` → mark the user as having blocked the bot. `TelegramRetryAfter` → wait and retry. `TelegramBadRequest` → log with context.
- FSM state lives in Redis (survives restarts). Unexpected input inside a flow re-prompts with a hint; it never fails silently.
- Middlewares: DB session per update, user upsert + last_seen, ban check, maintenance mode, per-user throttling, role loading.
- Balance changes happen only inside DB transactions with row locks; refunds are idempotent.
- Outbound HTTP: explicit timeouts; automatic retries only for safe reads; pause dependencies that keep failing.
- Store times in UTC; display them in Asia/Kolkata. Rotate logs; never log secrets.
- Exactly one polling instance at a time; say so in the README.

## 13. Security

- Ownership checks: users can only see their own orders, invoices and tickets.
- Validate and length-limit every input. Use ORM parameters only (no string-built SQL).
- Docker: non-root user, no exposed ports, Postgres/Redis not reachable from the internet.
- `.env.example` documents every variable; `.env` is git-ignored.

## 14. Tests (required)

- Unit: pricing (overrides, floors, rounding up, FX, loss guard), ledger integrity, the order state machine (each provider error, not-sent vs maybe-sent failures, partial/cancel refunds exactly once), invoice amount allocation and reservation, matching (exact, wrong amount, late, duplicate tx, fake token contract, TON comment, address normalization), FX and price fallbacks.
- Clients: respx-mocked provider, TronGrid, BSC RPC and toncenter responses, including errors, 429s, HTML bodies and timeouts.
- **Handler tests:** feed fake Telegram updates into the Dispatcher with a mocked Bot session (no network) and assert the bot's replies for EVERY command and EVERY callback button. Include: non-staff users hitting admin callbacks (denied), `/cancel` from every FSM state, double-tapping confirm, a banned user, maintenance mode.
- Concurrency: two simultaneous orders can't overdraw a balance; the same transfer seen twice is credited once.
- Every generated callback_data is ≤ 64 bytes.
- `scripts/smoke_test.py` (read-only, uses the real `.env`): bot token (`getMe`), DB, Redis, provider balance + services, TronGrid, BSC RPC, toncenter, FX and price sources. Prints a PASS/FAIL table.
- Coverage ≥ 85% for `app/services` and `app/payments`.

## 15. Build phases

1. Skeleton, config validation, Docker, models + first migration, logging, error handler.
2. Provider client, probe script, service sync, pricing/margin/FX.
3. Customer flows: start, menu, catalog, search, order flow, balance, profile, orders.
4. Order submitter, status poller, refunds, notifications.
5. Crypto payments: invoices, TRC20/BEP20/TON watchers, matching, unmatched queue, expiry.
6. Support desk.
7. Admin panel, broadcast, exports, settings, roles, audit.
8. Hardening: full test pass, smoke test, docs, final checklist.

## 16. Deliverables

- Source code, Alembic migrations, `Dockerfile`, `docker-compose.yml` (healthchecks, `restart: unless-stopped`, volumes; migrations run automatically on start), `.env.example`, and a `Makefile` (`up`, `down`, `logs`, `test`, `migrate`, `backup`, `restore`, `smoke`).
- `.env.example` must include at least: `BOT_TOKEN`, `OWNER_IDS`, `STAFF_CHAT_ID`, `LOG_CHAT_ID`, `SMMFREE_API_URL=https://smmfree.com/api/v2`, `SMMFREE_API_KEY`, `DATABASE_URL`, `REDIS_URL`, `SHOP_CURRENCY`, `DEFAULT_MARGIN_PERCENT`, `TIMEZONE`, `TRC20_ADDRESS`, `TRONGRID_API_KEY`, `BEP20_ADDRESS`, `BSC_RPC_URLS`, `BSC_CONFIRMATIONS`, `TON_ADDRESS`, `TONCENTER_API_KEY`, `MIN_DEPOSIT`, `INVOICE_EXPIRY_MINUTES`, plus the Postgres credentials used by compose.
- `README.md`:
  - step-by-step deployment on a fresh Ubuntu 24.04 VPS (install Docker, clone, fill in `.env`, `docker compose up -d --build`, run the smoke test);
  - how to get each key: BotFather token, my Telegram user ID, smmfree API key, TronGrid key, a BSC RPC URL that supports `eth_getLogs`, and a toncenter key from the @toncenter bot;
  - updating, backup/restore, troubleshooting, and the full command list.
- `DECISIONS.md`, `FEATURES_CHECKLIST.md` (every feature mapped to the test that proves it), and `QA_CHECKLIST.md` (a 15-minute manual test I run after deploying: start, a cheap test order, a $1 deposit, a ticket round-trip, an admin balance edit, a broadcast to myself).

## 17. Definition of done (verify each item yourself before reporting)

- [ ] `docker compose up -d --build` starts cleanly on an empty database.
- [ ] `ruff`, `mypy` and `pytest` pass with zero errors; coverage targets are met.
- [ ] Every command and button is covered by a passing handler test.
- [ ] `grep -rn "TODO\|FIXME\|NotImplementedError" app/` returns nothing.
- [ ] `scripts/smoke_test.py` passes with real keys (or clearly names what's missing).
- [ ] Final report to me: what was built, how to deploy it, what I must configure, and known limitations.
