# SMM Reseller Bot (smmfree.com, white-label)

A Telegram bot that resells smmfree.com services under your own brand. It adds your margin and takes
crypto deposits (USDT-TRC20, USDT-BEP20, TON) straight into **your own wallets**, crediting balances
automatically. It also includes a support desk and a full owner/admin panel.

- Customers never see "smmfree", provider service IDs or provider order IDs.
- Money is handled with `Decimal` and a double-entry-style ledger: every balance equals the sum of its ledger.
- Non-custodial: the server only knows your **public** addresses. No private keys or seed phrases, ever.
- Built with Python 3.12, aiogram 3, PostgreSQL 16, Redis 7, Docker. Long polling, so no domain or SSL is needed.

> **Run exactly one bot instance.** Telegram allows one long-polling connection per bot token. The bot
> also holds a Redis lock, so a second copy waits and then exits instead of fighting the first one.

---

## 1. Deploy on a fresh Ubuntu 24.04 VPS

Any small VPS works (1 vCPU / 1 GB RAM is enough). Log in as root (or a sudo user) and run:

```bash
# 1. Install Docker Engine + Compose plugin (official convenience script)
apt-get update && apt-get install -y ca-certificates curl git make
curl -fsSL https://get.docker.com | sh
docker --version && docker compose version

# 2. Get the code
git clone <your-repo-url> smm && cd smm/smmbot

# 3. Configure
cp .env.example .env
nano .env            # fill in the values — see section 2 below
chmod 600 .env

# 4. Start everything (bot, PostgreSQL, Redis, daily backups)
docker compose up -d --build

# 5. Check it
docker compose ps                 # all services "running"; postgres/redis/bot become "healthy"
docker compose logs -f bot        # Ctrl+C to stop following
make smoke                        # live PASS/FAIL table for every key and endpoint
```

When the bot starts, it sends every owner a status report in Telegram. It covers the database, Redis,
the smmfree balance, which crypto networks are enabled and the exchange rate. Then:

1. Open your bot in Telegram and send `/start`. You are the owner, so `/admin` works too.
2. In `/admin → 🧩 Services`, press **Sync now**. The first sync also runs automatically on start.
3. Review prices in `/admin → 💹 Pricing` (default margin: 50%).
4. Run the 15-minute manual test in [QA_CHECKLIST.md](QA_CHECKLIST.md).

Migrations run automatically every time the bot container starts. Nothing is exposed to the internet:
no ports are published, and PostgreSQL/Redis sit on an internal-only Docker network.

---

## 2. Getting each key and value

| Variable | Where to get it |
|---|---|
| `BOT_TOKEN` | Telegram → **@BotFather** → `/newbot` → copy the token (`123456789:AA...`). |
| `OWNER_IDS` | Your numeric Telegram user ID: message **@userinfobot** (or @RawDataBot). Several owners: `111,222`. |
| `STAFF_CHAT_ID` | Create a group for your team and add the bot. Then send any message in the group and read the chat id (e.g. by adding @RawDataBot briefly). Group IDs look like `-1001234567890`. |
| `LOG_CHAT_ID` | Optional second group/channel for the technical log (deposits, new orders, errors). Falls back to `STAFF_CHAT_ID`. |
| `SMMFREE_API_KEY` | smmfree.com → your account → **API** page. |
| `TRONGRID_API_KEY` | Sign up at **trongrid.io** → dashboard → *Create API key* (free). |
| `BSC_RPC_URLS` | Any BNB Smart Chain RPC that supports `eth_getLogs`. For example `https://bsc-rpc.publicnode.com` or `https://bsc-dataseed.bnbchain.org`, or a free endpoint from a provider such as Ankr, QuickNode, NodeReal, Chainstack or dRPC. List several, comma-separated, for failover. `make smoke` tests each one, including `eth_getLogs`. |
| `TONCENTER_API_KEY` | Telegram → **@toncenter** bot → get an API key for mainnet. Without a key toncenter allows ~1 request/second. |
| `TRC20_ADDRESS` / `BEP20_ADDRESS` / `TON_ADDRESS` | Receiving addresses from **your own self-custody wallets** (see below). |
| `POSTGRES_PASSWORD` | Make up a long random password, e.g. `openssl rand -hex 24`. Use the same value inside `DATABASE_URL`. |

### Use self-custody wallets, not exchange deposit addresses

Deposits are matched by **exact amount** (USDT) or by **comment** (TON). Use addresses from wallets
where *you* hold the keys: Trust Wallet, TronLink, MetaMask/Rabby (BEP20), Tonkeeper or MyTonWallet (TON).
**Do not use exchange deposit addresses.** Exchanges pool deposits and often require their own memo or tag.
That is especially true for TON, where an exchange expects *its* memo, not the invoice code, so payments
could be lost or delayed. The bot never needs your private keys. Addresses can only be changed in `.env`
(not from Telegram), which protects you if an admin's Telegram account is ever hijacked.

A network is offered to customers only when its address **and** its API key/RPC are set, and the start-up
check passes. For USDT, the start-up check also confirms the token's `decimals()`.

---

## 3. Everyday operations

| Task | Command |
|---|---|
| Start / rebuild | `make up` (= `docker compose up -d --build`) |
| Stop | `make down` (data is kept in Docker volumes) |
| Follow logs | `make logs` |
| Status / health | `make ps` |
| Live check of all keys | `make smoke` |
| Inspect the smmfree API | `make probe` (writes redacted samples into `tests/fixtures/`) |
| Back up now | `make backup` → `backups/smmbot-YYYYmmdd-HHMMSS.sql.gz` |
| Restore a backup | `make restore FILE=backups/smmbot-....sql.gz` |
| Apply migrations manually | `make migrate` (normally automatic) |
| Run all tests in Docker | `make test` |

### Updating

```bash
cd smm/smmbot
git pull
docker compose up -d --build     # migrations run automatically on start
make smoke
```

### Backups

The `backup` container runs `pg_dump` once a day and keeps the newest 7 dumps in `./backups/`
(change this with `BACKUP_KEEP`). Copy that folder off the server regularly, for example with `rsync`
or `rclone`. To restore, run `make restore FILE=backups/<file>.sql.gz`. It stops the bot, loads the dump and starts the bot again.

---

## 4. Bot commands

**Customers (private chat):** `/start`, `/menu`, `/new`, `/services`, `/balance`, `/deposit`, `/orders`,
`/order <id>`, `/support`, `/help`, `/cancel`. The reply-keyboard menu offers 🛒 New Order · 💰 Add Funds ·
👛 Balance · 📦 My Orders · 🎫 Support · 👤 Profile · ℹ️ Help. Menu buttons, commands and `/cancel` work from any step of any flow.

**Staff** (commands are shown only to them): `/admin` (panel), `/tickets` (support queues), `/audit`
(admins: check every balance against the ledger).

Roles: **owner** (from `OWNER_IDS`, cannot be removed) can do everything. **Admin** can do everything except
manage staff, and every admin balance change is also reported to the owners. **Support** gets the ticket desk
and a read-only user view. Owners add or remove staff in `/admin → ⚙️ Settings → 👮 Staff` by Telegram ID.

In groups the bot ignores messages. It only posts staff notifications there, at most about 20 per minute.

---

## 5. How money flows

- **Prices:** `price per 1000 = provider INR rate × FX(INR→shop) × (1 + margin%)`. The margin comes from the
  service override, else the category override, else the global margin. Charges are rounded **up** to cents.
  An order whose charge would not cover the provider cost is blocked, and the owner is alerted.
- **FX:** USD/INR updates every 6 hours from several free sources, with fallbacks and a sanity check. You can
  switch to a manual rate. The owner is alerted if the rate is older than 48 hours. Nothing is priced without a rate.
- **Orders:** confirming an order debits the balance atomically and queues the order. A worker submits orders
  one at a time. If the request may have reached smmfree but no answer came back (timeout), the order becomes
  **uncertain** and is *never* retried automatically. Check smmfree, then resolve it in
  `/admin → 📦 Orders → ⚠️ Uncertain`. Partial and canceled orders are refunded automatically, exactly once.
- **Deposits:** USDT invoices get a unique amount (requested amount + random cents) and are credited for the full
  amount received. TON invoices use the invoice code as the comment. Anything that doesn't match goes to
  `/admin → 💳 Payments → Unmatched` for a manual credit or ignore. A customer's "Payment problem" ticket can
  carry a tx hash. Staff can verify it on-chain and approve with one tap; the bot never credits from a hash alone.

---

## 6. Troubleshooting

| Symptom | What to do |
|---|---|
| Bot doesn't answer | `docker compose logs bot`. "Telegram rejected BOT_TOKEN" means the token is wrong. "Cannot reach Telegram" means the server has no outbound HTTPS. "Another instance is already polling" means another copy of the bot is running somewhere (stop it). |
| `Configuration error — please fix your .env file` | The message names each wrong variable. Fix them and run `docker compose up -d`. |
| "Ordering is temporarily unavailable" | smmfree said *Not enough funds* or *Invalid API key*. Top up smmfree (ordering resumes automatically once the balance is above your low-balance threshold), or fix the key and restart. You can also resume in `/admin → ⚙️ Settings`. |
| Prices show "—" / orders blocked | No exchange rate. Check `make smoke` for the FX rows, or set a manual USD/INR rate in `/admin → 💹 Pricing`. |
| TON not offered | No TON price source answered from your server (some exchanges geo-block). `make smoke` shows which ones work. TON reappears automatically. |
| A crypto network is "paused" | Its API/RPC failed the start-up check (down or key missing). The watcher re-checks automatically, and owners are alerted after 15 minutes of failures. |
| A deposit arrived but wasn't credited | Usually the amount that arrived differs (exchange fees) or the TON comment is missing. Find it in `/admin → 💳 Payments → Unmatched` and credit it to the user. |
| Balance doubts | `/audit` compares every balance with its ledger sum. |
| Disk filling up | Backups rotate (7 kept). Docker logs: `docker system prune` removes old images. |

Logs live in the `botlogs` Docker volume (`/app/logs/bot.log`, rotated) and in `docker compose logs`.
Secrets are redacted from logs.

---

## 7. Development

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
# needs a local PostgreSQL 16 and Redis 7 (or use `make test` for Docker)
export TEST_DATABASE_URL=postgresql+asyncpg://postgres@localhost:5432/smm_test
export TEST_REDIS_URL=redis://localhost:6379/15
make test-local      # ruff + mypy + pytest with coverage
```

Layout: `app/config.py` (settings), `app/db/` (models, Alembic migrations), `app/provider/` (smmfree client),
`app/services/` (pricing, FX, catalog, wallet, orders, support, stats…), `app/payments/` (TRC20/BEP20/TON
watchers, matching, invoices), `app/bot/` (routers, keyboards, middlewares, texts), and `app/workers/`.
All texts live in `app/bot/texts/en.py`, so more languages can be added.

See also [DECISIONS.md](DECISIONS.md), [FEATURES_CHECKLIST.md](FEATURES_CHECKLIST.md) and [QA_CHECKLIST.md](QA_CHECKLIST.md).
