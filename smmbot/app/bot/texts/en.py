"""English texts. Placeholders use str.format; string values are HTML-escaped by ``t``."""

from __future__ import annotations

TEXTS: dict[str, str] = {
    # ------------------------------------------------------------------ menu buttons
    "btn_new_order": "🛒 New Order",
    "btn_add_funds": "💰 Add Funds",
    "btn_balance": "👛 Balance",
    "btn_orders": "📦 My Orders",
    "btn_support": "🎫 Support",
    "btn_profile": "👤 Profile",
    "btn_help": "ℹ️ Help",
    "btn_back": "◀️ Back",
    "btn_home": "🏠 Menu",
    "btn_prev": "◀️",
    "btn_next": "▶️",
    "btn_search": "🔍 Search",
    "btn_cancel": "❌ Cancel",
    "btn_confirm": "✅ Confirm",
    "btn_order_this": "🛒 Order this service",
    "btn_refresh": "🔄 Refresh",
    "btn_refill": "♻️ Request refill",
    "btn_cancel_req": "⛔ Request cancel",
    "btn_paid": "✅ I've paid",
    "btn_cancel_invoice": "❌ Cancel invoice",
    "btn_payment_problem": "🎫 Payment problem",
    "btn_pay_wallet": "💎 Pay in wallet app",
    "btn_custom_amount": "✏️ Other amount",
    "btn_deposit_history": "🧾 Deposit history",
    "btn_new_ticket": "✍️ New ticket",
    "btn_my_tickets": "📂 My tickets",
    "btn_reply": "💬 Reply",
    "btn_close_ticket": "✅ Close ticket",
    "btn_skip": "⏭ Skip",
    "btn_faq": "❓ FAQ",
    "btn_referral": "🎁 Referral program",
    "btn_open_ticket": "📂 Open ticket",
    # ------------------------------------------------------------------ general
    "welcome_default": (
        "👋 <b>Welcome, {name}!</b>\n\n"
        "Boost your social media with fast, affordable services.\n"
        "Use the menu below to place an order, add funds or contact support."
    ),
    "main_menu": "🏠 <b>Main menu</b>\nChoose an option below.",
    "help_default": (
        "ℹ️ <b>How it works</b>\n\n"
        "1️⃣ Add funds with 💰 <b>Add Funds</b> (USDT TRC20/BEP20 or TON).\n"
        "2️⃣ Tap 🛒 <b>New Order</b>, pick a service, send your link and quantity.\n"
        "3️⃣ Confirm — your order starts automatically. Track it in 📦 <b>My Orders</b>.\n\n"
        "<b>Commands</b>\n"
        "/new — new order\n/services — browse services\n/balance — your balance\n"
        "/deposit — add funds\n/orders — your orders\n/order &lt;id&gt; — order details\n"
        "/support — contact support\n/cancel — cancel the current action\n/menu — main menu"
    ),
    "faq_default": (
        "❓ <b>FAQ</b>\n\n"
        "<b>How long does an order take?</b>\nMost orders start within minutes; large orders can take longer.\n\n"
        "<b>My order is partial or canceled.</b>\nThe undelivered part is refunded to your balance automatically.\n\n"
        "<b>My deposit hasn't arrived.</b>\nThe amount that arrives must match the invoice exactly. "
        "If something went wrong, tap 🎫 Payment problem on the invoice."
    ),
    "cancelled": "❌ Cancelled. You're back at the main menu.",
    "nothing_to_cancel": "Nothing to cancel. You're at the main menu.",
    "unknown_input": "🤔 I didn't understand that. Please use the menu buttons below.",
    "use_buttons": "Please use the buttons above, or /cancel to stop.",
    "error_generic": "⚠️ Something went wrong on our side. Please try again in a moment.",
    "banned": "🚫 Your account is blocked.{reason}\nContact support if you think this is a mistake.",
    "ban_reason": "\nReason: {reason}",
    "maintenance": "🛠 The bot is under maintenance. Please try again a little later.",
    "too_fast": "⏳ Too many requests — please slow down.",
    "rate_limited": "⏳ Please wait a few seconds before trying again.",
    "groups_only_staff": "",
    "expired_button": "This button has expired. Please open the menu again.",
    "access_denied": "⛔ Access denied.",
    "hint_link": "🔗 Please send the link as text (http(s) URL, t.me link or @username), or /cancel.",
    "hint_quantity": "🔢 Please send the quantity as a whole number, or /cancel.",
    "hint_amount": "✏️ Please send the amount as a number, or /cancel.",
    "hint_ticket": "✍️ Please send text, a photo or a document, or /cancel.",
    "hint_text": "Please send text, or /cancel.",
    "not_found": "Not found.",
    "page_indicator": "{page}/{pages}",
    # ------------------------------------------------------------------ balance / profile
    "balance": ("👛 <b>Your balance</b>: <b>{balance}</b>\n\nTotal deposited: {deposited}\nTotal spent: {spent}"),
    "profile": (
        "👤 <b>Profile</b>\n\n"
        "ID: <code>{tg_id}</code>\nName: {name}\nUsername: {username}\n"
        "Joined: {joined}\n\n"
        "Balance: <b>{balance}</b>\nTotal deposited: {deposited}\nTotal spent: {spent}\nOrders: {orders}"
    ),
    "profile_deposits_header": "\n\n<b>Last deposits</b>",
    "profile_deposit_line": "\n• {date} — {amount} ({network})",
    "profile_no_deposits": "\n\nNo deposits yet.",
    "referral_info": (
        "🎁 <b>Referral program</b>\n\n"
        "Invite friends with your personal link and earn <b>{percent}%</b> of every deposit they make.\n\n"
        "Your link:\n<code>{link}</code>\n\nInvited users: {count}"
    ),
    "referral_disabled": "The referral program is currently not available.",
    "referral_bonus_received": "🎁 Referral bonus: <b>+{amount}</b> from a friend's deposit. New balance: {balance}",
    # ------------------------------------------------------------------ catalog
    "catalog_platforms": "🛒 <b>Choose a platform</b>",
    "catalog_empty": "😔 No services are available right now. Please check back later.",
    "catalog_categories": "📂 <b>{platform}</b>\nChoose a category:",
    "catalog_services": "📋 <b>{category}</b>\nChoose a service:",
    "catalog_service_line": "#{id} · {name} — {price}/1000",
    "service_card": (
        "🧩 <b>{name}</b>\n\n"
        "Service ID: <code>{id}</code>\n"
        "Price: <b>{price}</b> per 1000\n"
        "Min / Max: {min} – {max}\n"
        "{extras}"
        "{description}"
    ),
    "service_refill_yes": "♻️ Refill: available\n",
    "service_refill_no": "♻️ Refill: not available\n",
    "service_cancel_yes": "⛔ Cancel: available\n",
    "service_cancel_no": "⛔ Cancel: not available\n",
    "service_description": "\n{description}",
    "service_unavailable": "😔 This service is not available right now.",
    "search_prompt": "🔍 Send a keyword (e.g. <i>instagram followers</i>) or a service ID.",
    "search_results": "🔍 Results for <b>{query}</b>:",
    "search_none": "😔 Nothing found for <b>{query}</b>. Try another keyword or /cancel.",
    "search_too_long": "Please send a shorter search (max 100 characters).",
    # ------------------------------------------------------------------ order flow
    "order_ask_link": (
        "🔗 <b>{name}</b>\n\nSend the link for this order (a profile, post or channel URL, "
        "a t.me link or @username).\n\n/cancel to stop."
    ),
    "order_bad_link": "❌ That doesn't look like a valid link. Send an http(s) URL, a t.me link or @username (no spaces, max 500 characters).",
    "order_ask_quantity": "🔢 Send the quantity (a whole number from <b>{min}</b> to <b>{max}</b>).\nPrice: {price} per 1000.",
    "order_bad_quantity": "❌ Please send a whole number from <b>{min}</b> to <b>{max}</b>.",
    "order_confirm": (
        "🧾 <b>Confirm your order</b>\n\n"
        "Service: {name} (#{id})\nLink: {link}\nQuantity: {quantity}\n"
        "Price: {price} per 1000\n\n"
        "<b>Total: {charge}</b>\nBalance after order: {after}"
    ),
    "order_insufficient": (
        "💸 <b>Not enough balance</b>\n\nTotal: {charge}\nYour balance: {balance}\n"
        "Missing: <b>{shortfall}</b>\n\nAdd funds and try again."
    ),
    "order_price_changed": "ℹ️ <b>The price has changed</b> since you last saw it. Please review the new total.",
    "order_placed": (
        "✅ <b>Order #{id} placed!</b>\n\nService: {name}\nQuantity: {quantity}\nCharged: {charge}\n"
        "New balance: {balance}\n\nWe'll notify you when it's done. Track it in 📦 My Orders."
    ),
    "order_already_processed": "This order was already processed.",
    "order_cancelled": "❌ Order cancelled. Nothing was charged.",
    "ordering_paused": "⏸ Ordering is temporarily unavailable. Please try again later — you have not been charged.",
    "order_unavailable": "😔 Pricing is temporarily unavailable. Please try again later — you have not been charged.",
    # ------------------------------------------------------------------ my orders
    "orders_title": "📦 <b>Your orders</b> ({total})",
    "orders_empty": "📦 You have no orders yet. Tap 🛒 New Order to start.",
    "orders_line": "{emoji} #{id} · {name} · {quantity} · {charge}",
    "order_detail": (
        "📦 <b>Order #{id}</b>\n\n"
        "Service: {name}\nLink: {link}\nQuantity: {quantity}\nCharge: {charge}\n"
        "Status: {emoji} <b>{status}</b>\nStart count: {start_count}\nRemains: {remains}\n"
        "{refunded}Date: {date}"
    ),
    "order_refunded_line": "Refunded: {amount}\n",
    "order_not_found": "Order not found.",
    "order_usage": "Usage: /order &lt;id&gt;",
    "order_refreshed": "Status refreshed.",
    "order_refresh_later": "Please wait a minute before refreshing again.",
    "status_queued": "Queued",
    "status_submitting": "Submitting",
    "status_processing": "In progress",
    "status_completed": "Completed",
    "status_partial": "Partial",
    "status_canceled": "Canceled",
    "status_failed": "Failed",
    "status_uncertain": "Being checked",
    # notifications
    "notify_order_completed": "✅ <b>Order #{id} completed!</b>\n{name} · {quantity}",
    "notify_order_partial": (
        "⚠️ <b>Order #{id} partially completed.</b>\n{name}\nNot delivered: {remains}\n"
        "Refunded: <b>{refund}</b> · New balance: {balance}"
    ),
    "notify_order_canceled": "❌ <b>Order #{id} was canceled.</b>\n{name}\nRefunded: <b>{refund}</b> · New balance: {balance}",
    "notify_order_failed": (
        "❌ <b>Order #{id} could not be placed.</b>\n{reason}\nRefunded: <b>{refund}</b> · New balance: {balance}"
    ),
    "fail_reason_generic": "The provider rejected the order.",
    "fail_reason_link": "The link was rejected. Please check it and order again.",
    "fail_reason_quantity": "The quantity was rejected for this service.",
    "fail_reason_service": "This service is no longer available.",
    "fail_reason_unavailable": "Ordering is temporarily unavailable.",
    "fail_reason_timeout": "We could not reach the provider for 30 minutes.",
    # ------------------------------------------------------------------ deposits
    "deposit_choose_network": "💰 <b>Add funds</b>\n\nYour balance: {balance}\nChoose a payment method:",
    "deposit_no_networks": "😔 Deposits are temporarily unavailable. Please try again later.",
    "deposit_network_unavailable": "😔 This payment method is temporarily unavailable.",
    "deposit_choose_amount": "💰 <b>{network}</b>\n\nChoose an amount or enter your own (minimum {min}):",
    "deposit_ask_amount": "✏️ Send the amount in {currency} (minimum {min}, maximum {max}).",
    "deposit_bad_amount": "❌ Please send a number between {min} and {max}.",
    "invoice": (
        "🧾 <b>Invoice {code}</b>\n\n"
        "Network: <b>{network}</b>\n"
        "Send exactly:\n<code>{amount}</code> {asset}\n\n"
        "To address:\n<code>{address}</code>\n"
        "{comment_block}"
        "You will receive: ≈ <b>{credit}</b>\n"
        "Expires: {expires}\n\n"
        "{warning}"
    ),
    "invoice_comment_block": "⚠️ <b>Comment / memo (required):</b>\n<code>{comment}</code>\n\n",
    "invoice_warning_usdt": (
        "⚠️ The amount that <b>ARRIVES</b> must match exactly — if your exchange or wallet deducts a fee, "
        "add it on top. Send <b>{asset} on {network}</b> only."
    ),
    "invoice_warning_ton": (
        "⚠️ Send <b>native TON</b> only, on the TON network, and include the comment exactly. "
        "You are credited for the amount that arrives."
    ),
    "invoice_created_failed": "😔 Could not create an invoice right now. Please try again in a minute.",
    "invoice_no_price": "😔 TON price is unavailable right now. Please choose another method.",
    "invoice_paid": "✅ <b>Payment received!</b>\n\nInvoice {code}: <b>+{amount}</b>\nNew balance: <b>{balance}</b>",
    "invoice_not_found_yet": "⏳ Payment not found yet. Blockchain confirmations can take a few minutes — we'll notify you automatically.",
    "invoice_already_paid": "✅ This invoice is already paid.",
    "invoice_cancelled": "❌ Invoice {code} cancelled.",
    "invoice_expired_notice": "⌛ Invoice {code} has expired. If you already paid, don't worry — tap 🎫 Payment problem or contact support.",
    "invoice_not_active": "This invoice is no longer active.",
    "invoice_check_wait": "Please wait {seconds}s before checking again.",
    "deposit_history_title": "🧾 <b>Recent deposits</b>",
    "deposit_history_empty": "🧾 No deposits yet.",
    "deposit_history_line": "• {date} — {amount} · {network} · {status}",
    "deposit_manual_credit": "✅ <b>Deposit credited:</b> +{amount}\nNew balance: <b>{balance}</b>",
    # ------------------------------------------------------------------ support (user)
    "support_menu": "🎫 <b>Support</b>\n\nOpen tickets: {open}/{max}\nHow can we help?",
    "ticket_choose_category": "🗂 Choose a topic for your ticket:",
    "ticket_cat_order": "📦 Order problem",
    "ticket_cat_payment": "💳 Payment problem",
    "ticket_cat_refill": "♻️ Refill request",
    "ticket_cat_cancel": "⛔ Cancel request",
    "ticket_cat_other": "💬 Other",
    "ticket_ask_ref_order": "🔢 Send the order ID this is about, or tap Skip.",
    "ticket_ask_ref_invoice": "🧾 Send the invoice code (e.g. INV-7K3P9Q), or tap Skip.",
    "ticket_bad_ref_order": "❌ Order not found in your account. Send a valid order ID or tap Skip.",
    "ticket_bad_ref_invoice": "❌ Invoice not found in your account. Send a valid invoice code or tap Skip.",
    "ticket_ask_txhash": "🔗 If you have the transaction hash (TxID), send it now — or tap Skip.",
    "ticket_bad_txhash": "❌ That doesn't look like a transaction hash. Send it again or tap Skip.",
    "ticket_ask_message": "✍️ Describe the problem in one message (text, a photo or a document).",
    "ticket_message_unsupported": "Please send text, a photo or a document.",
    "ticket_message_too_long": "Please keep the message under 3000 characters.",
    "ticket_created": "✅ <b>Ticket #{id} created.</b>\nOur team will reply here as soon as possible.",
    "ticket_limit": "You already have {max} open tickets. Please wait for a reply or close one first.",
    "ticket_rate_limited": "Please wait a minute before creating another ticket.",
    "tickets_title": "📂 <b>Your tickets</b>",
    "tickets_empty": "📂 You have no tickets yet.",
    "ticket_line": "{emoji} #{id} · {category} · {age}",
    "ticket_view_user": "🎫 <b>Ticket #{id}</b> · {category} · {status}\n{ref}\n{thread}",
    "ticket_ref_order": "Order: #{id}\n",
    "ticket_ref_invoice": "Invoice: {code}\n",
    "ticket_thread_line": "\n<b>{who}</b> · {date}\n{text}",
    "ticket_who_you": "You",
    "ticket_who_support": "Support",
    "ticket_media_photo": "[photo]",
    "ticket_media_document": "[document]",
    "ticket_ask_reply": "✍️ Send your reply (text, photo or document). /cancel to stop.",
    "ticket_reply_sent": "✅ Reply added to ticket #{id}.",
    "ticket_closed_user": "✅ Ticket #{id} closed. Thank you!",
    "ticket_is_closed": "This ticket is closed. Open a new one if you need more help.",
    "ticket_staff_reply": "💬 <b>Support reply — ticket #{id}</b>\n\n{text}\n\n<i>Swipe-reply to this message or use the button to answer.</i>",
    "ticket_closed_by_staff": "✅ Ticket #{id} was closed by support. Open a new ticket if you need more help.",
    "ticket_reopened": "♻️ Ticket #{id} was reopened.",
    "ticket_autoclosed": "⌛ Ticket #{id} was closed automatically because we didn't hear back from you. Open a new ticket anytime.",
    "status_open": "Open",
    "status_closed": "Closed",
    "refill_prefill": "Please refill order #{id}.",
    "cancel_prefill": "Please cancel order #{id}.",
    "payment_prefill": "Problem with invoice {code}.",
    # ------------------------------------------------------------------ support (staff)
    "staff_new_ticket": "🆕 <b>Ticket #{id}</b> · {category}\nFrom: {user}\n\n{text}",
    "staff_ticket_message": "💬 <b>Ticket #{id}</b> — new message from {user}\n\n{text}",
    "staff_queues_title": "🎫 <b>Support queues</b>",
    "staff_queue_title": "🎫 <b>{queue}</b> ({total})",
    "staff_queue_empty": "🎫 <b>{queue}</b>\nNo tickets here.",
    "staff_queue_unassigned": "Unassigned",
    "staff_queue_mine": "Mine",
    "staff_queue_open": "All open",
    "staff_queue_closed": "Closed",
    "staff_ticket_line": "{emoji} #{id} · {category} · {user} · {age}",
    "staff_ticket_view": (
        "🎫 <b>Ticket #{id}</b> · {category} · <b>{status}</b>\n"
        "Assigned: {assigned} · Waiting on: {awaiting}\n\n"
        "👤 {user_card}\n{linked}\n<b>Thread</b>{thread}"
    ),
    "staff_user_card": "{name} (@{username}) · ID <code>{tg_id}</code>\nBalance {balance} · Orders {orders} · Deposits {deposits}",
    "staff_linked_order": (
        "📦 Order #{id}: {name}\nLink: {link}\nQty {quantity} · {charge} · {status}\n"
        "Provider order ID: <code>{provider_id}</code>\n"
    ),
    "staff_linked_invoice": "🧾 Invoice {code}: {amount} {asset} on {network} · {status}\nCreated {created} · expires {expires}\n",
    "staff_thread_line": "\n<b>{who}</b> · {date}{note}\n{text}",
    "staff_note_marker": " · 📝 internal",
    "staff_btn_reply": "💬 Reply",
    "staff_btn_note": "📝 Internal note",
    "staff_btn_assign": "🙋 Assign to me",
    "staff_btn_close": "✅ Close",
    "staff_btn_reopen": "♻️ Reopen",
    "staff_btn_profile": "👤 User profile",
    "staff_btn_quick": "⚡ Quick replies",
    "staff_btn_verify": "🔎 Verify tx",
    "staff_btn_approve": "✅ Approve credit {amount}",
    "staff_btn_queues": "🎫 Queues",
    "staff_btn_manage_quick": "⚡ Manage quick replies",
    "staff_ask_reply": "✍️ Send your reply to ticket #{id} (text, photo or document). /cancel to stop.",
    "staff_ask_note": "📝 Send an internal note for ticket #{id} (not visible to the user). /cancel to stop.",
    "staff_reply_sent": "✅ Reply sent to ticket #{id}.",
    "staff_note_saved": "📝 Note saved on ticket #{id}.",
    "staff_reply_failed": "⚠️ Saved, but the user could not be reached (they may have blocked the bot).",
    "staff_assigned": "🙋 Ticket #{id} assigned to you.",
    "staff_closed": "✅ Ticket #{id} closed.",
    "staff_reopened": "♻️ Ticket #{id} reopened.",
    "staff_quick_title": "⚡ <b>Quick replies</b> — tap one to send it to ticket #{id}",
    "staff_quick_empty": "⚡ No quick replies yet. Admins can add them in /admin → 🎫 Support.",
    "staff_quick_manage": "⚡ <b>Quick replies</b>\nTap one to delete it.",
    "staff_quick_add": "➕ Add quick reply",
    "staff_quick_ask": "Send the new quick reply as <code>Title | Text</code>.",
    "staff_quick_added": "✅ Quick reply added.",
    "staff_quick_deleted": "🗑 Quick reply deleted.",
    "staff_quick_bad": "❌ Format: <code>Title | Text</code> (title up to 64 characters).",
    "staff_verify_none": "🔎 No transaction hash on this ticket. Ask the user for it.",
    "staff_verify_result": ("🔎 <b>Transaction check</b> ({network})\n<code>{tx}</code>\n\n{lines}"),
    "staff_verify_not_found": "❌ Transaction not found or not confirmed yet on {network}.",
    "staff_verify_error": "⚠️ Could not verify right now: {error}",
    "staff_verify_line": "{ok} {label}: {value}",
    "staff_approved": "✅ Credited {amount} to the user (transfer recorded, it can't be used again).",
    "staff_approve_failed": "❌ Could not credit: {reason}",
    "staff_swipe_unknown": "ℹ️ That message isn't linked to a ticket.",
    "staff_ticket_deeplink_only": "Ticket links are for staff only.",
    # ------------------------------------------------------------------ admin
    "admin_menu": "🛠 <b>Admin panel</b>\nRole: {role}",
    "adm_btn_dashboard": "📊 Dashboard",
    "adm_btn_pricing": "💹 Pricing",
    "adm_btn_services": "🧩 Services",
    "adm_btn_users": "👥 Users",
    "adm_btn_orders": "📦 Orders",
    "adm_btn_payments": "💳 Payments",
    "adm_btn_support": "🎫 Support",
    "adm_btn_broadcast": "📣 Broadcast",
    "adm_btn_settings": "⚙️ Settings",
    "adm_btn_audit": "🧾 Audit log",
    "adm_saved": "✅ Saved.",
    "adm_invalid": "❌ Invalid value. {hint}",
    "adm_cancelled": "Cancelled.",
    "adm_confirm_q": "Are you sure?",
    "adm_yes": "✅ Yes",
    "adm_no": "❌ No",
    "adm_owner_only": "⛔ Only the owner can do this.",
}

ADMIN_TEXTS: dict[str, str] = {
    "adm_input_cancel_hint": "<i>Send the value as a message, or tap Cancel.</i>",
    "adm_inherit": "inherit",
    "adm_yes_word": "yes",
    "adm_no_word": "no",
    # dashboard / audit
    "adm_dashboard": (
        "📊 <b>Dashboard</b>\n\n"
        "👥 Users: {users_total} · new today {users_today} · new 7d {users_7d} · active 7d {active_7d}\n"
        "💰 Deposits: today {dep_today} · 7d {dep_7d} · 30d {dep_30d} · all {dep_all}\n"
        "🛒 Sales: today {sales_today} · all {sales_all}\n"
        "🏭 Provider cost (all): {cost_all}\n"
        "📈 Profit: today {profit_today} · all {profit_all}\n"
        "📦 Orders: {statuses}\n"
        "🏦 Provider balance: {provider_balance}\n"
        "🎫 Open tickets: {open_tickets} · ❓ Unmatched deposits: {unmatched}\n"
        "🔄 Last service sync: {last_sync}\n"
        "💱 {fx}"
    ),
    "adm_fx_auto_line": "USD/INR {rate} ({source}, {age} ago)",
    "adm_fx_manual_line": "Manual USD/INR {rate}",
    "adm_fx_none_line": "⚠️ No USD/INR rate yet",
    "adm_audit_title": "🧾 <b>Audit log</b> ({total} entries)",
    "adm_audit_line": "• {date} · <b>{actor}</b> · {action} {target} {after}",
    "adm_btn_ledger_check": "🔍 Check balances vs ledger",
    "adm_ledger_ok": "✅ Every balance equals its ledger sum.",
    "adm_ledger_bad": "❌ <b>{count} balance(s) differ from the ledger:</b>",
    "adm_ledger_line": "• user {tg_id}: balance {balance} vs ledger {ledger}",
    # pricing
    "adm_pricing": (
        "💹 <b>Pricing</b> ({currency})\n\n"
        "Global margin: <b>{margin}%</b>\n"
        "Minimum price per 1000: {min_price}\n"
        "Minimum order charge: {min_charge}\n\n"
        "FX mode: <b>{mode}</b>\nAuto: {auto}\nManual USD/INR: {manual}"
    ),
    "adm_btn_global_margin": "✏️ Global margin",
    "adm_btn_min_price": "✏️ Min price/1000",
    "adm_btn_min_charge": "✏️ Min charge",
    "adm_btn_cat_margins": "📂 Category margins",
    "adm_btn_preview": "🔎 Preview a service",
    "adm_btn_fx_toggle": "💱 Switch FX to {mode}",
    "adm_btn_fx_manual": "✏️ Manual USD/INR",
    "adm_btn_fx_update": "🔄 Update FX now",
    "adm_btn_reset_overrides": "♻️ Reset all overrides",
    "adm_ask_global_margin": "Send the new global margin in percent (e.g. <code>50</code>).",
    "adm_ask_min_price": "Send the minimum price per 1000 in {currency} (0 = no floor).",
    "adm_ask_min_charge": "Send the minimum order charge in {currency} (0 = no minimum).",
    "adm_ask_fx_manual": "Send the manual USD/INR rate (e.g. <code>83.25</code>). FX mode switches to manual.",
    "adm_ask_preview": "Send a service ID to preview provider cost vs your price.",
    "adm_ask_cat_margin": "Margin for <b>{name}</b> (now: {current}). Send a percent, or <code>-</code> to inherit the global margin.",
    "adm_ask_margin": "Send a margin in percent, or <code>-</code> to inherit.",
    "adm_cat_margins": "📂 <b>Category margins</b> (· = inherits global)",
    "adm_preview": (
        "🔎 <b>#{id} {name}</b> (provider #{provider_id})\n"
        "Provider rate: ₹{rate} per 1000 · FX INR→shop {fx}\n"
        "Cost per 1000: {cost}\nMargin: {margin}% ({source})\nYour price per 1000: <b>{price}</b>\n"
        "Profit per 1000: {profit}{warning}"
    ),
    "adm_preview_loss": "\n🛑 <b>Price is not above cost — orders for this service are blocked.</b>",
    "adm_preview_no_fx": "⚠️ No exchange rate available — set one in 💹 Pricing.",
    "adm_fx_set_manual_first": "Set a manual rate first.",
    "adm_fx_updated": "USD/INR updated: {rate} ({source})",
    "adm_fx_update_failed": "FX update failed: {error}",
    "adm_reset_overrides_q": "♻️ Remove ALL category and service margin overrides? Everything will use the global margin.",
    "adm_overrides_reset": "All overrides removed.",
    # services
    "adm_services": (
        "🧩 <b>Services</b>\n\nTotal: {total} · visible to customers: {visible} · removed by provider: {unavailable}\n"
        "Last sync: {last_sync}"
    ),
    "adm_btn_sync": "🔄 Sync now",
    "adm_btn_browse": "📂 Browse",
    "adm_btn_search_svc": "🔍 Search",
    "adm_btn_price_changes": "📈 Recent price changes",
    "adm_sync_cooldown": "A sync just ran — please wait a couple of minutes.",
    "adm_provider_not_configured": "SMMFREE_API_KEY is not set.",
    "adm_sync_started": "Syncing…",
    "adm_sync_failed": "❌ Sync failed: {error}",
    "adm_sync_done": (
        "✅ <b>Sync complete</b>\n{total} services · {created} new · {removed} removed · {restored} restored\n"
        "{changes} price changes · {unsupported} unsupported types (imported disabled)"
    ),
    "adm_platforms": "📂 <b>Platforms</b>",
    "adm_no_services": "No services yet — run a sync first.",
    "adm_categories": "📂 <b>{platform}</b> — categories",
    "adm_category_card": (
        "📂 <b>Category #{id}</b>\nPlatform: {platform}\nProvider name: {name}\nShown as: {display}\n"
        "Enabled: {enabled}\nMargin: {margin}\nServices: {count}"
    ),
    "adm_btn_toggle": "🔁 Enable/disable",
    "adm_btn_services_list": "📋 Services",
    "adm_btn_rename": "✏️ Rename",
    "adm_btn_margin": "💹 Margin",
    "adm_btn_platform": "🗂 Change platform",
    "adm_btn_description": "📝 Description",
    "adm_btn_min": "⬇️ Custom min",
    "adm_btn_max": "⬆️ Custom max",
    "adm_btn_move": "🗂 Move (platform / category)",
    "adm_ask_cat_rename": "Send the new display name for this category.",
    "adm_ask_platform": "Send the platform name (e.g. <code>Instagram</code>).",
    "adm_ask_rename": "Send the new display name for this service.",
    "adm_ask_description": "Send the description customers will see (or <code>-</code> to clear).",
    "adm_ask_min": "Send a custom minimum between {min} and {max} (or <code>-</code> to clear).",
    "adm_ask_max": "Send a custom maximum between {min} and {max} (or <code>-</code> to clear).",
    "adm_ask_move": "Send <code>Platform / Category</code>, e.g. <code>Instagram / Followers</code>.",
    "adm_ask_svc_search": "Send a keyword or service ID (hidden services included).",
    "adm_service_list": "📋 <b>Services</b> (✅ visible · 🚫 hidden)",
    "adm_service_card": (
        "🧩 <b>Service #{id}</b>: {name}\n"
        "Provider #{provider_id}: {provider_name}\nType: {type}\nCategory: {category}\n"
        "Provider rate: ₹{rate}/1000 · limits {min}–{max}\nCustom min/max: {custom_min} / {custom_max}\n"
        "Margin: {margin}\nEnabled: {enabled} (reason: {reason}) · Available at provider: {available}\n"
        "Refill: {refill} · Cancel: {cancel}\nDescription: {description}"
    ),
    "adm_unsupported_type": "This service type needs parameters the API docs don't cover, so it can't be enabled.",
    "adm_provider_removed": "The provider removed this service; it can't be enabled until it returns.",
    "adm_nothing_found": "Nothing found.",
    "adm_search_results": "🔍 Results:",
    "adm_no_price_changes": "No provider price changes recorded yet.",
    "adm_price_changes_title": "📈 <b>Recent provider price changes</b> (INR per 1000)",
    "adm_price_change_line": "{arrow} #{provider_id} {name}: ₹{old} → ₹{new} · {date}",
    # users
    "adm_users": "👥 <b>Users</b>\nSearch by Telegram ID, @username, #internal-id or order ID (e.g. <code>o123</code>).",
    "adm_btn_find_user": "🔍 Find user",
    "adm_export_users": "📤 Users CSV",
    "adm_export_orders": "📤 Orders CSV",
    "adm_export_deposits": "📤 Deposits CSV",
    "adm_export_ledger": "📤 Ledger CSV",
    "adm_export_started": "Preparing export…",
    "adm_export_caption": "Export: {kind}",
    "adm_ask_user_find": "Send a Telegram ID, @username, #internal-id or order ID.",
    "adm_user_not_found": "User not found.",
    "adm_user_card": (
        "👤 <b>{name}</b> {username}\n"
        "Telegram ID: <code>{tg_id}</code> · internal #{id} · lang {language} · role <b>{role}</b>\n\n"
        "Balance: <b>{balance}</b>\nTotal deposited: {deposited}\nTotal spent: {spent}\n"
        "Orders: {orders} · Tickets: {tickets} · Referrals: {referrals}\nReferred by: {referrer}\n"
        "Banned: {banned}\nBlocked the bot: {blocked}\nJoined: {created} · Last seen: {seen}\n\n"
        "📝 Notes:\n{notes}"
    ),
    "adm_banned_yes": "yes — {reason}",
    "adm_btn_add_balance": "➕ Add balance",
    "adm_btn_sub_balance": "➖ Deduct balance",
    "adm_btn_ban": "🚫 Ban",
    "adm_btn_unban": "✅ Unban",
    "adm_btn_message": "✉️ Message",
    "adm_btn_notes": "📝 Notes",
    "adm_btn_user_orders": "📦 Orders",
    "adm_btn_user_deposits": "💰 Deposits",
    "adm_btn_user_tickets": "🎫 Tickets",
    "adm_btn_user_ledger": "📒 Ledger",
    "adm_history_ords": "📦 <b>Orders of {name}</b> ({total})",
    "adm_history_deps": "💰 <b>Deposits of {name}</b> ({total})",
    "adm_history_tks": "🎫 <b>Tickets of {name}</b> ({total})",
    "adm_history_led": "📒 <b>Ledger of {name}</b> ({total})",
    "adm_order_line": "{emoji} #{id} {name} · {quantity} · {charge} · {date}",
    "adm_ticket_line": "{emoji} #{id} {category} · {date}",
    "adm_ledger_entry": "• {date} · {type} · {amount} → {after} · {comment}",
    "adm_ask_add_amount": "➕ Add balance to <b>{name}</b> (now {balance}). Send the amount in {currency}.",
    "adm_ask_sub_amount": "➖ Deduct balance from <b>{name}</b> (now {balance}). Send the amount in {currency}.",
    "adm_ask_reason": "Now send the reason (it's stored in the ledger and shown to the user).",
    "adm_insufficient": "❌ Not enough balance to deduct (balance {balance}).",
    "adm_balance_done": "✅ Balance changed by {amount}.",
    "adm_user_balance_notice": "💳 Your balance was adjusted by <b>{amount}</b>.\nReason: {reason}\nNew balance: {balance}",
    "adm_owner_balance_notice": "🧾 Admin <b>{admin}</b> changed a balance by {amount} for {user}. Reason: {reason}",
    "adm_cannot_ban_staff": "Staff accounts can't be banned (remove the role first).",
    "adm_ask_ban_reason": "🚫 Send the ban reason for <b>{name}</b>.",
    "adm_banned_done": "🚫 User banned.",
    "adm_unbanned_done": "User unbanned.",
    "adm_ask_message": "✉️ Send the message for <b>{name}</b>.",
    "adm_ask_note": "📝 Send a staff note for <b>{name}</b> (<code>-</code> clears all notes).",
    "adm_message_to_user": "📩 <b>Message from support</b>\n\n{text}",
    "adm_message_sent": "✅ Message delivered.",
    "adm_message_failed": "⚠️ The user could not be reached (they may have blocked the bot).",
    # orders
    "adm_orders": "📦 <b>Orders</b>",
    "adm_btn_find_order": "🔍 Find by ID",
    "adm_btn_uncertain": "⚠️ Uncertain",
    "adm_btn_recent_orders": "📋 Recent",
    "adm_ask_order_find": "Send an order ID.",
    "adm_order_card": (
        "📦 <b>Order #{id}</b> {emoji} <b>{status}</b> (provider: {provider_status})\n"
        "User: {user}\nService: {service} (#{service_id})\nLink: {link}\n"
        "Quantity: {quantity} · Price/1000: {price}\nCharge: {charge} · Refunded: {refunded}\n"
        "Provider order ID: <code>{provider_id}</code> · Provider charge: {provider_charge}\n"
        "Provider rate ₹{rate}/1000 · FX {fx}\nCost: {cost} · Profit: {profit}\n"
        "Start count: {start_count} · Remains: {remains}\nLast error: {error}\n"
        "Created: {created} · Finished: {finished}"
    ),
    "adm_btn_force_refresh": "🔄 Force status refresh",
    "adm_btn_placed": "✅ Placed → enter provider order ID",
    "adm_btn_not_placed": "❌ Not placed → refund",
    "adm_btn_refund_full": "💸 Full refund",
    "adm_btn_refund_partial": "💸 Partial refund",
    "adm_btn_open_user": "👤 Open user",
    "adm_uncertain_title": "⚠️ <b>Uncertain orders</b> ({total}) — check each on smmfree, then resolve it.",
    "adm_recent_title": "📋 <b>Recent orders</b> ({total})",
    "adm_refresh_not_possible": "Only orders in progress with a provider order ID can be refreshed.",
    "adm_provider_error": "Provider error: {error}",
    "adm_status_now": "Provider status: {status}",
    "adm_refund_full_q": "💸 Refund the remaining amount of order #{id} to the customer?",
    "adm_not_placed_q": "❌ Confirm order #{id} was NOT placed at smmfree and refund it in full?",
    "adm_refund_failed": "Refund failed: {error}",
    "adm_refunded": "Refunded {amount}.",
    "adm_refund_notice": "💸 Order #{id}: <b>{amount}</b> was refunded to your balance. New balance: {balance}",
    "adm_owner_refund_notice": "🧾 Admin <b>{admin}</b> refunded {amount} on order #{id}.",
    "adm_ask_refund": "Send the amount to refund (max {max}).",
    "adm_not_uncertain": "This order is not uncertain anymore.",
    "adm_ask_provider_id": "Send the smmfree order ID for order #{id}.",
    "adm_hint_provider_id": "Send the numeric provider order ID.",
    # payments
    "adm_payments_title": "💳 <b>Payments</b> (addresses come from .env and can't be changed here)",
    "adm_net_line": "\n<b>{label}</b> — {status}\n<code>{address}</code>\nToday: {today} ({count} paid)",
    "adm_net_enabled": "✅ enabled",
    "adm_net_last_ok": " · checked {age} ago",
    "adm_net_failing": "⚠️ failing for {age}",
    "adm_net_issue": "⏸ paused: {issue}",
    "adm_net_disabled": "➖ not configured",
    "adm_payments_limits": "\nMinimum deposit: {min} · Invoice lifetime: {expiry} min · Unmatched: {unmatched}",
    "adm_btn_min_deposit": "✏️ Min deposit",
    "adm_btn_expiry": "✏️ Invoice lifetime",
    "adm_btn_recent_deposits": "📥 Recent deposits",
    "adm_btn_unmatched": "❓ Unmatched ({n})",
    "adm_btn_daily_totals": "📅 Daily totals",
    "adm_ask_min_deposit": "Send the minimum deposit in {currency}.",
    "adm_ask_expiry": "Send the invoice lifetime in minutes (5–1440).",
    "adm_recent_deposits": "📥 <b>Recent deposits</b> ({total})",
    "adm_deposit_line": "• {date} · {amount} · {user} · {ref}",
    "adm_unmatched_title": "❓ <b>Unmatched deposits</b> ({total})",
    "adm_unmatched_empty": "✅ No unmatched deposits.",
    "adm_unmatched_card": (
        "❓ <b>Transfer #{id}</b> · {status}\nNetwork: {network}\nAmount: <b>{amount} {asset}</b>\n"
        "From: <code>{sender}</code>\nTx: <code>{tx}</code>\nTime: {time}\nComment: {comment}\nReason: {reason}"
    ),
    "adm_btn_credit_user": "✅ Credit to user",
    "adm_btn_ignore": "🙈 Ignore",
    "adm_ignored": "Ignored.",
    "adm_not_unmatched": "This transfer is no longer unmatched.",
    "adm_ask_credit_user": "Send the user's Telegram ID or @username to credit.",
    "adm_ask_credit_amount": "Crediting <b>{user}</b>. Send the amount in {currency} (suggested at current rate: {suggestion}).",
    "adm_credited": "✅ Credited {amount} to {user}.",
    "adm_daily_title": "📅 <b>Paid invoices per network (last 7 days)</b>",
    # broadcast
    "adm_broadcast": "📣 <b>Broadcast</b>\nRecipients (not banned, not blocked): {recipients}",
    "adm_broadcast_line": "• #{id} {status}: sent {sent}, failed {failed}, blocked {blocked} / {total}",
    "adm_btn_new_broadcast": "✍️ New broadcast",
    "adm_btn_stop_broadcast": "⏹ Stop #{id}",
    "adm_ask_broadcast_content": "Send the broadcast message: text, or a photo with a caption. Formatting is kept.",
    "adm_broadcast_caption_long": "Caption is too long (max 1024 characters).",
    "adm_broadcast_text_long": "Text is too long (max 4000 characters).",
    "adm_broadcast_bad_content": "Please send text or a photo.",
    "adm_ask_broadcast_button": "Optional URL button: send <code>Button text | https://link</code>, or tap Skip.",
    "adm_broadcast_bad_button": "Format: <code>Button text | https://link</code> (text up to 64 characters).",
    "adm_broadcast_preview_failed": "❌ Preview failed: {error}\nSend the content again.",
    "adm_broadcast_confirm": "☝️ This is the preview. Send it to all recipients?",
    "adm_btn_send_broadcast": "✅ Send",
    "adm_broadcast_started": "📣 Broadcast starting…",
    "adm_broadcast_queued": "✅ Broadcast #{id} queued for {total} users. Progress updates above.",
    "adm_broadcast_progress": "📣 Broadcast progress: sent {sent} · failed {failed} · blocked {blocked} / {total}",
    "adm_broadcast_done": "✅ <b>Broadcast #{id} finished</b>\nSent: {sent} · Failed: {failed} · Blocked: {blocked} · Total: {total}",
    "adm_broadcast_stopped": "⏹ Broadcast stopped.",
    # settings
    "adm_settings": (
        "⚙️ <b>Settings</b>\n\n"
        "Maintenance mode: {maintenance}\nOrdering: {ordering}\n"
        "Referral program: {referral} ({percent}%)\n"
        "Low provider balance alert: ₹{low}\nTicket auto-close: {autoclose} h\n"
        "Notifications — deposits: {n_deposits} · orders: {n_orders} · tickets: {n_tickets}"
    ),
    "adm_ordering_active": "▶️ active",
    "adm_ordering_paused": "⏸ paused ({reason})",
    "adm_ordering_resumed": "Ordering resumed.",
    "adm_btn_maintenance": "🛠 Toggle maintenance",
    "adm_btn_welcome": "✏️ Welcome",
    "adm_btn_help_text": "✏️ Help",
    "adm_btn_faq_text": "✏️ FAQ",
    "adm_btn_referral": "🎁 Toggle referral",
    "adm_btn_referral_percent": "✏️ Referral %",
    "adm_btn_low_balance": "✏️ Low balance alert",
    "adm_btn_autoclose": "✏️ Auto-close hours",
    "adm_btn_notify_deposits": "🔔 Deposits",
    "adm_btn_notify_orders": "🔔 Orders",
    "adm_btn_notify_tickets": "🔔 Tickets",
    "adm_btn_resume": "▶️ Resume ordering",
    "adm_btn_staff": "👮 Staff",
    "adm_ask_welcome": "Send the new welcome text (HTML formatting allowed, <code>{name}</code> = user's name). <code>-</code> restores the default.",
    "adm_ask_help": "Send the new help text (formatting allowed). <code>-</code> restores the default.",
    "adm_ask_faq": "Send the new FAQ text (formatting allowed). <code>-</code> restores the default.",
    "adm_ask_ref_percent": "Send the referral bonus percent (0–50).",
    "adm_ask_low_balance": "Send the low provider balance alert threshold in INR.",
    "adm_ask_autoclose": "Send after how many hours of no reply from the user a ticket closes (e.g. 72).",
    "adm_text_preview": "👀 Preview:",
    "adm_staff_title": "👮 <b>Staff</b> (owners come from OWNER_IDS and can't be removed)",
    "adm_staff_line": "• {role}: {name} (<code>{tg_id}</code>)",
    "adm_btn_remove_staff": "➖ Remove {name}",
    "adm_btn_add_admin": "➕ Add admin",
    "adm_btn_add_support": "➕ Add support",
    "adm_ask_staff_id": "Send the Telegram user ID of the new {role}. (They can find it with @userinfobot.)",
    "adm_staff_welcome": "👮 You were given the <b>{role}</b> role. Use /admin to open the panel.",
    "adm_cannot_remove_owner": "Owners can't be removed here (edit OWNER_IDS in .env).",
    # hints
    "adm_hint_percent": "Send a number between 0 and 10000.",
    "adm_hint_percent_or_clear": "Send a percent (0–10000) or - to inherit.",
    "adm_hint_amount": "Send a positive amount with at most 2 decimals.",
    "adm_hint_fx": "Send a USD/INR rate between 30 and 300.",
    "adm_hint_service_id": "Send an existing service ID.",
    "adm_hint_name": "Send a name of 1–200 characters.",
    "adm_hint_platform": "Send a platform name up to 32 characters (no ':').",
    "adm_hint_platform_clash": "That platform already has a category with this name.",
    "adm_hint_description": "Keep it under 2000 characters.",
    "adm_hint_range": "Send a whole number between {min} and {max}.",
    "adm_hint_min_le_max": "Custom min must not exceed custom max.",
    "adm_hint_move": "Format: Platform / Category",
    "adm_hint_search": "Send 1–100 characters.",
    "adm_hint_reason": "Send a reason of 1–300 characters.",
    "adm_hint_text": "Send text up to 3500 characters.",
    "adm_hint_html": "Telegram rejected the formatting: {error}",
    "adm_hint_minutes": "Send a whole number of minutes between 5 and 1440.",
    "adm_hint_hours": "Send a whole number of hours (1–1440).",
    "adm_hint_ref_percent": "Send a percent between 0 and 50.",
    "adm_hint_tg_id": "Send a numeric Telegram user ID.",
    "adm_hint_already_owner": "That user is an owner already.",
    # reports
    "daily_report": (
        "🗓 <b>Daily summary (yesterday)</b>\n\n"
        "New users: {new_users}\nOrders: {orders}\nDeposits: {deposits}\nSales: {sales}\n"
        "Provider cost: {cost}\nProfit: <b>{profit}</b>"
    ),
}

ALERT_TEXTS: dict[str, str] = {
    "alert_error": "🐞 <b>Error</b> in update {update_id}\n<pre>{trace}</pre>",
    "alert_error_spike": "🚨 <b>Error spike</b>: {count} errors in the last {minutes} minutes. Check the logs.",
    "alert_loss": (
        "🛑 <b>Order blocked: price below cost</b>\nService #{service_id}: charge {charge} ≤ cost {cost}.\n"
        "Check the margin and the exchange rate in /admin → 💹 Pricing."
    ),
    "log_new_order": "🛒 New order #{id} · {charge} · user {tg_id}",
    "alert_admin_approved_deposit": "🧾 Admin {admin} approved a deposit of {amount} for user {tg_id} (ticket #{ticket}).",
    "alert_uncertain": (
        "🕵️ <b>Order #{id} is uncertain</b>\n{detail}\nThe request may have reached smmfree. Check the provider "
        "panel, then resolve it in /admin → 📦 Orders → ⚠️ Uncertain."
    ),
    "log_uncertain": "🕵️ Order #{id} marked uncertain: {detail}",
    "alert_unknown_status": (
        "❓ <b>Order #{id}</b> has had an unknown provider status (<code>{status}</code>) for 3 days. "
        "Please check it on smmfree."
    ),
    "log_deposit": "💰 Deposit <b>+{amount}</b> · {network} · {crypto} {asset} · user {tg_id}{invoice}",
    "log_unmatched": (
        "❓ <b>Unmatched deposit</b> #{id}: {crypto} {asset} on {network} — {reason}{comment}\n"
        "Review it in /admin → 💳 Payments → Unmatched."
    ),
    "log_unmatched_comment": "\nComment: <code>{comment}</code>",
    "alert_watcher_down": (
        "📡 <b>Payment watcher down</b>: {network} has been failing for 15+ minutes.\n"
        "Last error: <code>{error}</code>\nDeposits on this network are delayed (not lost)."
    ),
    "alert_fx_stale": (
        "⚠️ <b>Exchange rate problem</b>\nUSD/INR could not be updated and the stored rate is missing or older "
        "than 48 hours. Set a manual rate in /admin → 💹 Pricing."
    ),
    "alert_paused_funds": (
        "⛔ <b>Ordering paused</b>: smmfree replied <code>{error}</code>.\nTop up your smmfree balance; ordering "
        "resumes automatically once the balance is above your low-balance threshold (or resume manually in "
        "/admin → ⚙️ Settings)."
    ),
    "alert_paused_key": (
        "⛔ <b>Ordering paused</b>: smmfree replied <code>{error}</code>.\nFix SMMFREE_API_KEY in .env and restart "
        "the bot, then resume in /admin → ⚙️ Settings. Deposits and support still work."
    ),
    "alert_resumed": "▶️ Ordering resumed automatically (provider balance ₹{balance}).",
    "alert_low_balance": "💸 <b>Low provider balance</b>: ₹{balance} (threshold ₹{threshold}). Top up on smmfree.",
    "log_sync": "🧩 <b>Service sync</b>: {total} services, {created} new, {removed} removed",
    "log_sync_change": "{arrow} provider #{id}: ₹{old} → ₹{new} /1000",
    "log_sync_more": "…and {count} more price changes",
}

BOOT_TEXTS: dict[str, str] = {
    "boot_title": "🤖 <b>Bot started</b>\nBot: @{username}\n✅ Database\n✅ Redis",
    "boot_net_ok": "✅ {network}",
    "boot_net_disabled": "❌ {network}: disabled — {error}",
    "boot_net_paused": "⚠️ {network}: paused until reachable ({error})",
    "boot_net_missing": "➖ {network}: not configured",
    "boot_provider_ok": "✅ smmfree balance: {balance} {currency}",
    "boot_provider_error": "❌ smmfree: {error}",
    "boot_ordering_paused_key": "⏸ Ordering paused (deposits and support still work)",
    "boot_provider_unreachable": "⚠️ smmfree unreachable: {error}",
    "boot_provider_missing": "⚠️ SMMFREE_API_KEY not set — ordering unavailable",
    "boot_fx_ok": "✅ USD/INR rate: {rate}",
    "boot_fx_missing": "⚠️ FX rate unavailable: {error} — set a manual rate in /admin → 💹 Pricing",
    "boot_ordering_paused": "⏸ Ordering is paused ({reason})",
    "boot_ton_price_missing": "⚠️ TON price unavailable — TON hidden until a price source answers",
}

TEXTS.update(ADMIN_TEXTS)
TEXTS.update(ALERT_TEXTS)
TEXTS.update(BOOT_TEXTS)
