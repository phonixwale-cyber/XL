# Decisions

Where the spec was ambiguous, the safest reasonable option was chosen and recorded here.

## Project & tooling
1. **Location.** The repository already contained an unrelated project, so the bot lives in a self-contained
   `smmbot/` directory: code, Docker files, docs and `SPEC.md`. Nothing outside it was changed. Run every
   command from `smmbot/`.
2. **Versions (pinned).** Python 3.12, aiogram 3.34.0, SQLAlchemy 2.1.9 (async + asyncpg 0.32.0),
   Alembic 1.20.1, redis-py 8.2.0, httpx 0.29.0, pydantic-settings 2.16.3. Dev: pytest 9.2, pytest-asyncio 1.5,
   respx 0.23.1, ruff 0.17.6, mypy 2.4.1.
3. **Live verification.** The build environment's network policy blocked smmfree.com, TronGrid, BSC RPCs,
   toncenter and all FX/price APIs, so none could be called live during the build. Every client follows the
   documented formats and is tested with respx mocks (errors, 429s, HTML bodies, timeouts).
   `scripts/smoke_test.py` checks each endpoint from your server, and `scripts/probe_provider.py` dumps the real
   smmfree response so the parser can be checked. The Docker stack itself **was** verified: `docker compose up`
   on an empty database, migrations, healthchecks, backup and restore, and the containerised test suite.
4. **Handler tests** use a small mocked aiogram `BaseSession` (as the spec asks). aiogram 3.34's bundled pytest
   plugin is disabled with `-p no:aiogram`. Coverage runs with `concurrency = ["greenlet", "thread"]` so lines
   executed inside SQLAlchemy's async greenlets are counted.

## Provider (smmfree)
5. **Service id field:** `service` (standard SMM API v2), with `id` accepted as a fallback. Rows without
   id/name/rate/min/max are skipped and logged.
6. **Order submission failures.** Connect errors, connect timeouts, pool timeouts and *proxy CONNECT refusals*
   mean "not sent": retried with backoff for up to 30 minutes, then failed + refunded. Read/write timeouts,
   dropped connections, **5xx and non-JSON/HTML replies** mean "maybe sent", so the order becomes `uncertain`
   and is never retried. The API has no idempotency key, and a gateway error can hide a placed order.
   HTTP 429 is treated like `Too many requests` (not placed, retried after a pause).
7. **`Not enough funds` / `Invalid API key`.** The current order fails and is refunded, new orders are paused
   (customers see "temporarily unavailable" and are never charged), and owners are alerted. Orders already
   queued wait; any order queued for more than 30 minutes is refunded. Ordering resumes automatically when a
   balance check succeeds and the balance is at least the low-balance threshold (default ₹500), or manually in
   Settings.
8. **Partial without `remains`.** No automatic refund (the amount can't be computed safely). It is logged, and
   staff can refund manually in `/admin → Orders`.
9. **Unknown statuses** stay non-terminal and keep being polled; owners are alerted once after 3 days.
10. **Polling cadence:** first check 2 minutes after submission, then every 1 min (order younger than 10 min),
    2 min (< 1 h), 5 min (< 6 h), 10 min (< 24 h), 15 min after that. Status errors back off to at least 2 minutes.
11. **Service sync:** at start-up, then every 6 hours. Any sync (including a manual one) resets the clock, so
    automatic syncs never run more than hourly. `Incorrect service ID` disables the service and requests an
    early sync, which still respects the hourly floor. Manual "Sync now" has a 2-minute cooldown.
    Services the provider removes are disabled, and re-enabled automatically if they come back (unless an admin
    disabled them).
12. **Non-`Default` types** are imported disabled and **cannot be enabled** from the panel: the bot only ever
    sends `service`, `link`, `quantity`.
13. **Category derivation.** If `category` is present it is used as the category name, and the platform is
    detected from category, then name. Otherwise both are derived from the service name with keyword rules.
    Unknown values go to "Other". Owners can rename, re-platform and move services.

## Pricing & money
14. **Precision.** Price per 1000 is kept at 4 decimals (rounded up), so very cheap services don't become free
    or wildly overpriced. Charges are rounded **up** to cents (minimum $0.01). Partial refunds are rounded
    **down** to cents. Deposit credits are rounded **down** to cents.
15. **Loss guard** compares the charge with the *unrounded* provider cost: `charge ≤ cost` blocks the order and
    alerts the owner (deduplicated per service, every 30 minutes).
16. **FX sources (USD/INR):** open.er-api.com, frankfurter.dev, and the fawazahmed0 currency-api (jsdelivr, with
    a pages.dev mirror). A new rate must be within 30–300 and move less than 25% from the last good rate.
    In an INR shop, FX is still needed for USDT/TON deposits.
17. **TON/USD sources:** Binance, OKX, CoinGecko, Bybit (first valid answer wins, cached 60 s). With no price,
    TON is hidden from the deposit menu.
18. **`total_spent`** is net (charges minus refunds). `total_deposited` counts deposits only (not admin credits).
19. **Ledger idempotency keys** (`charge:order:N`, `refund:order:N:auto`, `deposit:transfer:N`, `ref:transfer:N`)
    add a database-level guarantee on top of the status-guarded transitions.

## Crypto payments
20. **USDT unique amounts:** cents offsets 0.01–0.99 on top of the requested amount (converted at USD/INR in an
    INR shop). If all are taken, the range widens in +1.00 steps. Allocation runs under a PostgreSQL advisory
    transaction lock per network.
21. **Matching window** = invoice creation → `reserved_until` (expiry + 15 min grace), and includes canceled
    and expired invoices. A late-but-within-grace payment, or a payment to an invoice the user replaced, is
    still credited, because the amount is unique while reserved.
22. **TRC20 sub-index.** TronGrid's TRC20 endpoint has no log index, so the sub-index is
    `<sender>:<raw value>`. The tx-hash verification path computes the same value, so a transfer can never be
    credited twice through the two paths. Two identical transfers (same sender, same value) inside one
    transaction would collapse into one; that practically never happens.
23. **Cursors:** TRC20 re-scans a 5-minute overlap (dedup by unique key). First runs start ~10 minutes back
    (TRC20/TON) or at the safe head (BEP20), so old history doesn't flood the Unmatched queue.
24. **TON after expiry.** A valid comment is credited at the lower of the locked and current rates. If no current
    rate is available, the transfer goes to the Unmatched queue instead of being guessed. TON invoice amounts
    are rounded up to 0.01 TON; the customer is credited for what actually arrives.
25. **TON tap-to-pay** uses Tonkeeper's universal link `https://app.tonkeeper.com/transfer/<addr>?amount=<nano>&text=<comment>`
    (Telegram buttons only accept http(s)/tg). The QR uses `ton://transfer/...`. The link format could not be
    re-verified live from the build environment.
26. **Hash verification** never credits automatically. Support can run the check; **approving a credit requires
    the admin role**, because support is limited to tickets and read-only user data. Each approval is audited and
    reported to owners when done by an admin.
27. **Network start-up.** A token-decimals mismatch disables the network permanently until restart. A dependency
    that is down only *pauses* that network; its watcher re-checks and re-enables it automatically.

## Bot behaviour
28. **Every command, menu button and `/cancel`** is registered on the first router, so it works from any FSM
    state. The staff router runs before customer flows so `/admin`, `/tickets` and `/audit` also work from any state.
29. **Refill / cancel requests** create the support ticket immediately with a pre-filled message. The customer
    can add details with Reply. Each request counts toward the 3-open-tickets limit and the 1-per-minute rate limit.
30. **Owner-editable texts** (welcome/help/FAQ) are Telegram HTML. They are validated by sending a preview to the
    editor first; `{name}` in the welcome text is replaced with the customer's escaped first name.
31. **Roles:** owners come only from `OWNER_IDS`. A user removed from `OWNER_IDS` is demoted to admin on their
    next update instead of silently keeping owner rights. Owners can add staff by Telegram ID even before that
    person has started the bot. Bans apply to customers only (demote staff first). Staff keep access in
    maintenance mode.
32. **Referral:** the referrer is recorded at the user's first `/start` (even while the program is off). The bonus
    is paid on deposits, including manually credited unmatched deposits, only while the program is enabled.
    Admin credits never pay a bonus. No self-referral.
33. **Throttling:** 8 updates per 3 seconds per user; owners are exempt. If Redis is down, the check is skipped
    rather than blocking everyone.
34. **Limits:** single deposit and single admin balance edit capped at 100,000 in shop currency.
35. **Broadcasts** go to users who are not banned and haven't blocked the bot, at about 20 messages per second,
    with RetryAfter handling. Progress (cursor + counters) is stored after every batch of 25, so a restart resumes
    where it stopped. The admin sees a real preview before confirming.
36. **Group messages** (staff/log chats) are rate-limited in-process to 20 per minute per chat. Owner alerts are
    deduplicated with a Redis key and cooldown.
37. **CSV exports** prefix cells starting with `= + - @` (except numbers) with `'` to prevent spreadsheet formula
    injection.
38. **Single instance:** besides Telegram's own conflict detection, the bot holds a Redis lock (renewed every
    30 s). A second instance waits up to 90 s, then exits with a clear message.
39. **Start-up:** a missing or unreachable database or Redis exits (Docker restarts the bot). `getMe` is retried
    5 times on network errors. A rejected token exits immediately with a clear log line. Every other dependency
    (smmfree, a chain API, FX) only disables its own feature.
40. **Logs** go to stderr and a rotated file in the `botlogs` Docker volume (a named volume, so the non-root
    container user can write to it). Known secrets and anything shaped like a bot token are redacted.
41. **Daily summary** is sent at 09:00 in `TIMEZONE`, covering the previous local day. It is sent at most once
    per day, even across restarts.
42. **The admin input dispatcher** treats every text prompt as one FSM state plus a `kind`, each kind registered
    with its required role. The role is checked again when the value arrives, so a forged state can't bypass it.
