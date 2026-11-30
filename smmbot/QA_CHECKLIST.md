# 15-minute manual QA after deploying

Do this once after the first deploy and after every update. You need: your owner Telegram account, a second
Telegram account (or a friend) as a "customer", $2–3 of USDT on TRC20 or BEP20 (or a little TON) in a
self-custody wallet, and a few rupees of smmfree balance.

## 0. Health (1 min)
- [ ] `docker compose ps`: `bot`, `postgres`, `redis` are running and healthy; `backup` is running.
- [ ] `make smoke` ends with `RESULT: PASS` (warnings for unused networks are fine).
- [ ] You received the **🤖 Bot started** report in Telegram, with ✅ for the database, Redis, smmfree and
      each network you configured.

## 1. Start & menu (2 min) — as the customer
- [ ] `/start` shows the welcome text and the 7-button menu.
- [ ] Tap every menu button once: 🛒 New Order, 💰 Add Funds, 👛 Balance, 📦 My Orders, 🎫 Support, 👤 Profile, ℹ️ Help.
- [ ] Start a new order, and halfway through tap 👛 Balance: the balance appears and the order flow is gone.
      Then `/cancel` says nothing to cancel.

## 2. A $1 deposit (4 min) — as the customer
- [ ] 💰 Add Funds → pick your network → ✏️ Other amount → `1`.
- [ ] The invoice shows the exact amount (e.g. `1.37`), the address, a QR code, the expiry time and the warning.
      For TON it also shows the comment and a "Pay in wallet app" button.
- [ ] Send **exactly** that amount from your self-custody wallet. Make sure the amount that *arrives* is exact,
      so add any wallet fee on top.
- [ ] Within about 1–3 minutes: "✅ Payment received", and the balance has increased. Optionally tap ✅ I've paid
      to check immediately.
- [ ] As owner: the log chat shows "💰 Deposit …", and `/admin → 💳 Payments` shows today's total.

## 3. A cheap test order (3 min) — as the customer
- [ ] 🛒 New Order → pick the cheapest service you're happy to test (e.g. a small view package on your own post).
- [ ] Send the link, then the minimum quantity, check the confirmation card (total, balance after), and tap ✅ Confirm.
      Tap Confirm a second time: "already processed", and no second order.
- [ ] "Order #N placed". Within about 2 minutes `/admin → 📦 Orders → 📋 Recent` shows it as **In progress** with
      a provider order ID. The customer view never shows the provider ID.
- [ ] Later: the customer gets "✅ Order completed" (or a partial/canceled notice with a refund).

## 4. Ticket round-trip (2 min)
- [ ] Customer: 🎫 Support → ✍️ New ticket → 💬 Other → send a message with a photo.
- [ ] The staff group gets "🆕 Ticket #N" with an **Open ticket** button. Tap it; it opens in your private chat with the bot.
- [ ] Owner: 💬 Reply → type an answer. The customer receives it, swipe-replies to it, and you receive that reply.
- [ ] Owner: ✅ Close. The customer is notified.

## 5. Admin balance edit (1 min) — as owner
- [ ] `/admin → 👥 Users → 🔍 Find user` → send the customer's @username.
- [ ] ➕ Add balance → `0.50` → reason `QA test`. The customer gets a notice with the reason. The ledger view shows
      an `admin_credit` row, and `/audit` says every balance matches.
- [ ] ➖ Deduct the same `0.50` back with a reason.

## 6. Broadcast to yourself (1 min) — as owner
- [ ] Temporarily ban the customer account (`/admin → 👥 Users → 🚫 Ban`) so only staff receive it, or just accept
      that every user gets it.
- [ ] `/admin → 📣 Broadcast → ✍️ New broadcast` → send "QA broadcast ✅" → ⏭ Skip button → check the preview → ✅ Send.
- [ ] You receive the message; the progress message updates, then "Broadcast finished" shows the sent/failed/blocked counts.
- [ ] Unban the customer again.

## 7. Wrap-up (1 min)
- [ ] `/admin → 📊 Dashboard` shows the deposit, the sale, and the provider balance.
- [ ] `make backup` creates a new file in `backups/`.
