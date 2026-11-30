"""Handler tests: Add Funds (every button), user support desk and staff desk."""

from __future__ import annotations

import json
from decimal import Decimal

import httpx
import respx
from aiogram.methods import AnswerCallbackQuery, SendDocument, SendMessage, SendPhoto
from sqlalchemy import select

from app.bot.callbacks import DepCb, StTkCb, TkCb
from app.bot.texts import t
from app.db.enums import InvoiceStatus, Role, TicketStatus
from app.db.models import Invoice, MessageRef, Ticket, TicketMessage, User
from app.payments.trc20 import USDT_TRC20
from app.services.settings import SettingsService
from app.services.support import SupportService
from tests.conftest import ADMIN_TG, OWNER_TG, SUPPORT_TG, TRC20_ADDR, USER_TG, create_user
from tests.harness import markup_data, texts_of

TG = "https://trongrid.test"


async def user_id_of(h, tg_id: int) -> int:
    async with h.ctx.sessionmaker() as s:
        return (await s.execute(select(User.id).where(User.tg_id == tg_id))).scalar_one()


# ------------------------------------------------------------------ deposits
async def test_deposit_menu_lists_networks(h):
    for trigger in ("/deposit", t("btn_add_funds")):
        reqs = await h.send(USER_TG, trigger)
        data = markup_data(reqs)
        assert DepCb(a="net", net="trc20").pack() in data and DepCb(a="net", net="ton").pack() in data
    assert "Choose a payment method" in await h.click_text(USER_TG, DepCb(a="menu"))


async def test_deposit_menu_hides_unavailable_networks(h):
    h.ctx.prices.price = None  # TON price unavailable -> TON hidden
    h.ctx.network_issues["bep20"] = "down"
    reqs = await h.send(USER_TG, "/deposit")
    data = markup_data(reqs)
    assert DepCb(a="net", net="trc20").pack() in data
    assert DepCb(a="net", net="ton").pack() not in data and DepCb(a="net", net="bep20").pack() not in data
    assert t("deposit_network_unavailable") in await h.click_text(USER_TG, DepCb(a="net", net="ton"))
    h.ctx.networks.clear()
    assert t("deposit_no_networks") in await h.send_text(USER_TG, "/deposit")


async def test_deposit_preset_creates_invoice_with_qr(h):
    reqs = await h.click(USER_TG, DepCb(a="net", net="trc20"))
    data = markup_data(reqs)
    assert DepCb(a="amt", net="trc20", amt="10").pack() in data and DepCb(a="own", net="trc20").pack() in data
    reqs = await h.click(USER_TG, DepCb(a="amt", net="trc20", amt="10"))
    photo = next(r for r in reqs if isinstance(r, SendPhoto))
    assert "Invoice INV-" in photo.caption and TRC20_ADDR in photo.caption and "ARRIVES" in photo.caption
    async with h.ctx.sessionmaker() as s:
        inv = (await s.execute(select(Invoice))).scalar_one()
        assert inv.message_id is not None
    assert f"<code>{inv.amount.normalize():f}" in photo.caption or f"<code>{inv.amount:.2f}" in photo.caption
    data = markup_data(reqs)
    assert DepCb(a="paid", inv=inv.id).pack() in data and DepCb(a="cx", inv=inv.id).pack() in data
    assert DepCb(a="prob", inv=inv.id).pack() in data


async def test_ton_invoice_has_comment_and_wallet_link(h):
    reqs = await h.click(USER_TG, DepCb(a="amt", net="ton", amt="10"))
    photo = next(r for r in reqs if isinstance(r, SendPhoto))
    assert "Comment / memo" in photo.caption and "native TON" in photo.caption
    assert any(d.startswith("https://app.tonkeeper.com/transfer/") for d in markup_data(reqs))


async def test_custom_amount_flow(h):
    assert "Send the amount" in await h.click_text(USER_TG, DepCb(a="own", net="trc20"))
    assert "between" in await h.send_text(USER_TG, "abc")
    assert "between" in await h.send_text(USER_TG, "0.5")
    reqs = await h.send(USER_TG, "$12.5")
    assert any(isinstance(r, SendPhoto) for r in reqs)
    assert t("unknown_input") in await h.send_text(USER_TG, "13")  # flow finished


async def test_paid_button_checks_chain_and_credits(h):
    await h.click(USER_TG, DepCb(a="amt", net="trc20", amt="10"))
    async with h.ctx.sessionmaker() as s:
        inv = (await s.execute(select(Invoice))).scalar_one()
    from app.payments.watcher import PaymentWatcher

    h.ctx.watchers["trc20"] = PaymentWatcher(h.ctx, h.ctx.networks["trc20"])
    with respx.mock:
        respx.get(f"{TG}/v1/accounts/{TRC20_ADDR}/transactions/trc20").mock(
            return_value=httpx.Response(200, json={"success": True, "data": []})
        )
        assert t("invoice_not_found_yet") in await h.click_text(USER_TG, DepCb(a="paid", inv=inv.id))
        assert "wait" in await h.click_text(USER_TG, DepCb(a="paid", inv=inv.id))
        await h.ctx.redis.delete(f"paidcheck:{inv.id}")
        row = {
            "transaction_id": "t1",
            "token_info": {"address": USDT_TRC20},
            "block_timestamp": int(inv.created_at.timestamp() * 1000) + 5000,
            "from": "TSender",
            "to": TRC20_ADDR,
            "type": "Transfer",
            "value": str(int(inv.amount * 10**6)),
        }
        respx.get(f"{TG}/v1/accounts/{TRC20_ADDR}/transactions/trc20").mock(
            return_value=httpx.Response(200, json={"success": True, "data": [row]})
        )
        text = await h.click_text(USER_TG, DepCb(a="paid", inv=inv.id))
    assert "Payment received" in text
    assert t("invoice_already_paid") in await h.click_text(USER_TG, DepCb(a="paid", inv=inv.id))
    assert t("invoice_not_active") in await h.click_text(USER_TG, DepCb(a="cx", inv=inv.id))


async def test_cancel_invoice_and_ownership(h):
    await h.click(USER_TG, DepCb(a="amt", net="trc20", amt="10"))
    async with h.ctx.sessionmaker() as s:
        inv = (await s.execute(select(Invoice))).scalar_one()
    async with h.ctx.sessionmaker() as s:
        await create_user(s, 5555)
    for action in ("paid", "cx", "prob"):
        assert t("not_found") in await h.click_text(5555, DepCb(a=action, inv=inv.id))
    assert "cancelled" in await h.click_text(USER_TG, DepCb(a="cx", inv=inv.id))
    async with h.ctx.sessionmaker() as s:
        assert (await s.get(Invoice, inv.id)).status == InvoiceStatus.CANCELED


async def test_deposit_history(h):
    assert t("deposit_history_empty") in await h.click_text(USER_TG, DepCb(a="hist"))
    await h.click(USER_TG, DepCb(a="amt", net="trc20", amt="10"))
    assert "Recent deposits" in await h.click_text(USER_TG, DepCb(a="hist"))


async def test_payment_problem_opens_ticket_with_txhash(h):
    await h.click(USER_TG, DepCb(a="amt", net="trc20", amt="10"))
    async with h.ctx.sessionmaker() as s:
        inv = (await s.execute(select(Invoice))).scalar_one()
    assert "transaction hash" in await h.click_text(USER_TG, DepCb(a="prob", inv=inv.id))
    assert t("ticket_bad_txhash") in await h.send_text(USER_TG, "short")
    assert t("ticket_ask_message") in await h.send_text(USER_TG, "a" * 64)
    reqs = await h.send(USER_TG, "I paid but nothing arrived")
    assert "Ticket #1 created" in "".join(texts_of(reqs))
    async with h.ctx.sessionmaker() as s:
        ticket = await s.get(Ticket, 1)
        assert ticket.invoice_id == inv.id and ticket.tx_hash == "a" * 64
        msg = (await s.execute(select(TicketMessage))).scalar_one()
        assert inv.code in msg.text


# ------------------------------------------------------------------ user support
async def test_support_menu_and_new_ticket_flow(h):
    for trigger in ("/support", t("btn_support")):
        reqs = await h.send(USER_TG, trigger)
        assert TkCb(a="new").pack() in markup_data(reqs)
    assert "Open tickets" in await h.click_text(USER_TG, TkCb(a="menu"))
    reqs = await h.click(USER_TG, TkCb(a="new"))
    assert TkCb(a="cat", cat="order").pack() in markup_data(reqs)
    assert "order ID" in await h.click_text(USER_TG, TkCb(a="cat", cat="order"))
    assert t("ticket_bad_ref_order") in await h.send_text(USER_TG, "123")
    assert t("ticket_ask_message") in await h.click_text(USER_TG, TkCb(a="skip"))
    reqs = await h.send(USER_TG, photo=True, caption="screenshot")
    assert "Ticket #1 created" in "".join(texts_of(reqs))
    staff_msgs = [r for r in reqs if isinstance(r, SendMessage) and r.chat_id == h.ctx.config.staff_chat_id]
    assert staff_msgs and "Ticket #1" in staff_msgs[0].text
    assert "https://t.me/testbot?start=ticket_1" in markup_data(reqs)
    async with h.ctx.sessionmaker() as s:
        m = (await s.execute(select(TicketMessage))).scalar_one()
        assert m.media_type == "photo" and m.file_id == "photo-file-id" and m.text == "screenshot"


async def test_ticket_categories_and_other(h):
    assert t("ticket_ask_message") in await h.click_text(USER_TG, TkCb(a="cat", cat="other"))
    assert t("ticket_message_unsupported") in "".join(texts_of(await h.send(USER_TG, sticker=True)))
    assert t("ticket_message_too_long") in await h.send_text(USER_TG, "x" * 3001)
    assert "created" in await h.send_text(USER_TG, "hello")
    assert t("expired_button") in await h.click_text(USER_TG, TkCb(a="cat", cat="nonsense"))
    assert t("expired_button") in await h.click_text(USER_TG, TkCb(a="skip"))
    # payment category asks for invoice, then tx hash, skip both
    assert "invoice code" in await h.click_text(USER_TG, TkCb(a="cat", cat="payment"))
    assert t("ticket_bad_ref_invoice") in await h.send_text(USER_TG, "INV-NOPE22")
    assert "transaction hash" in await h.click_text(USER_TG, TkCb(a="skip"))
    assert t("ticket_ask_message") in await h.click_text(USER_TG, TkCb(a="skip"))
    assert t("ticket_rate_limited") in await h.send_text(USER_TG, "second ticket too fast")


async def test_ticket_limit_three_open(h):
    async with h.ctx.sessionmaker() as s:
        user = await create_user(s, USER_TG)
        from app.db.enums import TicketCategory

        for _ in range(3):
            await SupportService(s).create_ticket(user, TicketCategory.OTHER, text="x")
        await s.commit()
    reqs = await h.click(USER_TG, TkCb(a="new"))
    assert any(isinstance(r, AnswerCallbackQuery) and "3 open tickets" in (r.text or "") for r in reqs)


async def create_ticket_for(h, tg_id: int = USER_TG, text: str = "help me") -> int:
    from app.db.enums import TicketCategory

    async with h.ctx.sessionmaker() as s:
        user = await create_user(s, tg_id)
        ticket = await SupportService(s).create_ticket(user, TicketCategory.OTHER, text=text)
        await s.commit()
        return ticket.id


async def test_my_tickets_view_reply_close(h):
    assert t("tickets_empty") in await h.click_text(USER_TG, TkCb(a="list"))
    tid = await create_ticket_for(h)
    reqs = await h.click(USER_TG, TkCb(a="list"))
    assert TkCb(a="v", id=tid, page=0).pack() in markup_data(reqs)
    assert "help me" in await h.click_text(USER_TG, TkCb(a="v", id=tid))
    assert t("ticket_ask_reply") in await h.click_text(USER_TG, TkCb(a="rp", id=tid))
    reqs = await h.send(USER_TG, document=True, caption="log file")
    assert f"ticket #{tid}" in "".join(texts_of(reqs))
    assert any(isinstance(r, SendMessage) and r.chat_id == h.ctx.config.staff_chat_id for r in reqs)
    assert "closed" in await h.click_text(USER_TG, TkCb(a="cl", id=tid))
    assert t("ticket_is_closed") in await h.click_text(USER_TG, TkCb(a="rp", id=tid))
    async with h.ctx.sessionmaker() as s:
        await create_user(s, 5555)
    for action in ("v", "rp", "cl"):
        assert t("not_found") in await h.click_text(5555, TkCb(a=action, id=tid))


async def test_user_swipe_reply_goes_to_ticket(h):
    tid = await create_ticket_for(h)
    async with h.ctx.sessionmaker() as s:
        await SupportService(s).add_ref(USER_TG, 777, tid)
        await s.commit()
    reqs = await h.send(USER_TG, "more details", reply_to_message_id=777)
    assert f"ticket #{tid}" in "".join(texts_of(reqs))
    async with h.ctx.sessionmaker() as s:
        texts = [m.text for m in (await s.execute(select(TicketMessage))).scalars()]
        assert "more details" in texts


# ------------------------------------------------------------------ staff desk
async def staff(h, tg_id: int, role: Role) -> None:
    async with h.ctx.sessionmaker() as s:
        await create_user(s, tg_id, role=role)


async def test_non_staff_cannot_use_staff_callbacks(h):
    tid = await create_ticket_for(h)
    for data in (
        StTkCb(a="menu"),
        StTkCb(a="q", q="open"),
        StTkCb(a="v", id=tid),
        StTkCb(a="cl", id=tid),
        StTkCb(a="ap", id=tid, x=0),
        StTkCb(a="qrm"),
    ):
        reqs = await h.click(USER_TG, data)
        assert any(isinstance(r, AnswerCallbackQuery) and r.text == t("access_denied") for r in reqs), data
    assert t("access_denied") in await h.send_text(USER_TG, "/tickets")
    # support cannot approve credits or manage quick replies
    await staff(h, SUPPORT_TG, Role.SUPPORT)
    reqs = await h.click(SUPPORT_TG, StTkCb(a="qrm"))
    assert any(isinstance(r, AnswerCallbackQuery) and r.text == t("access_denied") for r in reqs)


async def test_staff_queues_view_assign_reply_note_close(h):
    tid = await create_ticket_for(h)
    await staff(h, SUPPORT_TG, Role.SUPPORT)
    assert "Support queues" in await h.send_text(SUPPORT_TG, "/tickets")
    assert "Support queues" in await h.click_text(SUPPORT_TG, StTkCb(a="menu"))
    reqs = await h.click(SUPPORT_TG, StTkCb(a="q", q="unassigned"))
    assert StTkCb(a="v", id=tid).pack() in markup_data(reqs)
    assert "No tickets" in await h.click_text(SUPPORT_TG, StTkCb(a="q", q="mine"))
    assert "No tickets" in await h.click_text(SUPPORT_TG, StTkCb(a="q", q="closed"))
    text = await h.click_text(SUPPORT_TG, StTkCb(a="v", id=tid))
    assert f"Ticket #{tid}" in text and "help me" in text
    assert "assigned" in await h.click_text(SUPPORT_TG, StTkCb(a="as", id=tid))
    assert StTkCb(a="v", id=tid).pack() in markup_data(await h.click(SUPPORT_TG, StTkCb(a="q", q="mine")))
    assert "Send your reply" in await h.click_text(SUPPORT_TG, StTkCb(a="rp", id=tid))
    reqs = await h.send(SUPPORT_TG, "We are on it")
    assert any(isinstance(r, SendMessage) and r.chat_id == USER_TG and "We are on it" in r.text for r in reqs)
    assert "internal note" in await h.click_text(SUPPORT_TG, StTkCb(a="nt", id=tid))
    reqs = await h.send(SUPPORT_TG, "user seems legit")
    assert not any(isinstance(r, SendMessage) and r.chat_id == USER_TG for r in reqs)
    async with h.ctx.sessionmaker() as s:
        notes = (await s.execute(select(TicketMessage).where(TicketMessage.is_internal_note.is_(True)))).scalars().all()
        assert len(notes) == 1
        ticket = await s.get(Ticket, tid)
        assert ticket.awaiting == "user"
    reqs = await h.click(SUPPORT_TG, StTkCb(a="cl", id=tid))
    assert any(isinstance(r, SendMessage) and r.chat_id == USER_TG and "closed by support" in r.text for r in reqs)
    reqs = await h.click(SUPPORT_TG, StTkCb(a="ro", id=tid))
    assert any(isinstance(r, SendMessage) and r.chat_id == USER_TG and "reopened" in r.text for r in reqs)
    assert t("not_found") in await h.click_text(SUPPORT_TG, StTkCb(a="v", id=999))


async def test_staff_media_reply_and_swipe_reply(h):
    tid = await create_ticket_for(h)
    await staff(h, SUPPORT_TG, Role.SUPPORT)
    await h.click(SUPPORT_TG, StTkCb(a="rp", id=tid))
    reqs = await h.send(SUPPORT_TG, photo=True, caption="see screenshot")
    assert any(isinstance(r, SendPhoto) and r.chat_id == USER_TG for r in reqs)
    await h.click(SUPPORT_TG, StTkCb(a="rp", id=tid))
    reqs = await h.send(SUPPORT_TG, document=True, caption="invoice")
    assert any(isinstance(r, SendDocument) and r.chat_id == USER_TG for r in reqs)
    # swipe reply on a message the bot sent to staff
    view = await h.click(SUPPORT_TG, StTkCb(a="v", id=tid))
    async with h.ctx.sessionmaker() as s:
        ref = (await s.execute(select(MessageRef).where(MessageRef.chat_id == SUPPORT_TG))).scalars().first()
    assert ref is not None and view
    reqs = await h.send(SUPPORT_TG, "swiped answer", reply_to_message_id=ref.message_id)
    assert any(isinstance(r, SendMessage) and r.chat_id == USER_TG and "swiped answer" in r.text for r in reqs)
    # a swipe on an unrelated message falls through to normal handling
    assert t("unknown_input") in await h.send_text(SUPPORT_TG, "random", reply_to_message_id=123456)


async def test_staff_deeplink_opens_ticket(h):
    tid = await create_ticket_for(h)
    await staff(h, ADMIN_TG, Role.ADMIN)
    assert f"Ticket #{tid}" in await h.send_text(ADMIN_TG, f"/start ticket_{tid}")
    assert t("not_found") in await h.send_text(ADMIN_TG, "/start ticket_999")


async def test_assigned_staff_gets_user_messages_privately(h):
    tid = await create_ticket_for(h)
    await staff(h, SUPPORT_TG, Role.SUPPORT)
    await h.click(SUPPORT_TG, StTkCb(a="as", id=tid))
    await h.click(USER_TG, TkCb(a="rp", id=tid))
    reqs = await h.send(USER_TG, "any news?")
    assert any(isinstance(r, SendMessage) and r.chat_id == SUPPORT_TG and "any news?" in r.text for r in reqs)


async def test_quick_replies_manage_and_send(h):
    tid = await create_ticket_for(h)
    await staff(h, ADMIN_TG, Role.ADMIN)
    assert t("staff_quick_empty") in await h.click_text(ADMIN_TG, StTkCb(a="qr", id=tid))
    assert "Title | Text" in await h.click_text(ADMIN_TG, StTkCb(a="qra"))
    assert "Format" in await h.send_text(ADMIN_TG, "no separator")
    assert t("staff_quick_added") in await h.send_text(ADMIN_TG, "Refill | Your refill was requested.")
    reqs = await h.click(ADMIN_TG, StTkCb(a="qr", id=tid))
    send_btn = next(d for d in markup_data(reqs) if d.startswith("st:qs:"))
    reqs = await h.click(ADMIN_TG, send_btn)
    assert any(isinstance(r, SendMessage) and r.chat_id == USER_TG and "refill was requested" in r.text for r in reqs)
    reqs = await h.click(ADMIN_TG, StTkCb(a="qrm"))
    del_btn = next(d for d in markup_data(reqs) if d.startswith("st:qrd:"))
    assert t("staff_quick_deleted") in await h.click_text(ADMIN_TG, del_btn)
    assert t("not_found") in await h.click_text(ADMIN_TG, StTkCb(a="qs", id=tid, x=999))


async def test_verify_tx_and_one_tap_approve(h):
    await h.click(USER_TG, DepCb(a="amt", net="trc20", amt="10"))
    async with h.ctx.sessionmaker() as s:
        inv = (await s.execute(select(Invoice))).scalar_one()
    await h.click(USER_TG, DepCb(a="prob", inv=inv.id))
    tx_hash = "ab" * 32
    await h.send(USER_TG, tx_hash)
    await h.send(USER_TG, "paid already")
    async with h.ctx.sessionmaker() as s:
        ticket = (await s.execute(select(Ticket))).scalar_one()
    await staff(h, ADMIN_TG, Role.ADMIN)
    from app.payments.addresses import tron_to_hex

    our_hex = tron_to_hex(TRC20_ADDR)[2:]
    info = {
        "id": tx_hash,
        "blockTimeStamp": int(inv.created_at.timestamp() * 1000) + 60_000,
        "receipt": {"result": "SUCCESS"},
        "log": [
            {
                "address": tron_to_hex(USDT_TRC20)[2:],
                "topics": [
                    "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef",
                    "0" * 24 + "11" * 20,
                    "0" * 24 + our_hex,
                ],
                "data": hex(int(inv.amount * 10**6))[2:].rjust(64, "0"),
            }
        ],
    }
    with respx.mock:
        respx.post(f"{TG}/walletsolidity/gettransactioninfobyid").mock(return_value=httpx.Response(200, json=info))
        reqs = await h.click(ADMIN_TG, StTkCb(a="vx", id=ticket.id))
    text = "".join(texts_of(reqs))
    assert "Transaction check" in text and "✅ Our address" in text and "✅ Already used: no" in text
    approve = next(d for d in markup_data(reqs) if d.startswith("st:ap:"))
    reqs = await h.click(ADMIN_TG, approve)
    assert any(isinstance(r, SendMessage) and r.chat_id == USER_TG and "Payment received" in r.text for r in reqs)
    async with h.ctx.sessionmaker() as s:
        user = (await s.execute(select(User).where(User.tg_id == USER_TG))).scalar_one()
        assert user.balance == inv.amount
    # approving again is refused (transfer already used)
    reqs = await h.click(ADMIN_TG, approve)
    assert any(isinstance(r, AnswerCallbackQuery) and "already credited" in (r.text or "") for r in reqs)
    async with h.ctx.sessionmaker() as s:
        user = (await s.execute(select(User).where(User.tg_id == USER_TG))).scalar_one()
        assert user.balance == inv.amount


async def test_verify_without_hash_and_not_found(h):
    tid = await create_ticket_for(h)
    await staff(h, SUPPORT_TG, Role.SUPPORT)
    assert t("staff_verify_none") in await h.click_text(SUPPORT_TG, StTkCb(a="vx", id=tid))
    async with h.ctx.sessionmaker() as s:
        ticket = await s.get(Ticket, tid)
        ticket.tx_hash = "cd" * 32
        await s.commit()
    with respx.mock:
        respx.post(f"{TG}/walletsolidity/gettransactioninfobyid").mock(return_value=httpx.Response(200, json={}))
        respx.post("https://rpc1.test").mock(
            return_value=httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": None})
        )
        respx.post("https://rpc2.test").mock(
            return_value=httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": None})
        )
        respx.get("https://toncenter.test/api/v2/getTransactions").mock(
            return_value=httpx.Response(200, json={"ok": True, "result": []})
        )
        h.ctx.networks["ton"].min_interval = 0
        text = await h.click_text(SUPPORT_TG, StTkCb(a="vx", id=tid))
    assert "not found" in text
    assert t("expired_button") in await h.click_text(OWNER_TG, StTkCb(a="ap", id=tid, x=0))


async def test_ticket_autoclose_worker(h):
    from datetime import timedelta

    from app.utils.timeutil import utcnow
    from app.workers.misc import TicketAutoCloseWorker

    tid = await create_ticket_for(h)
    async with h.ctx.sessionmaker() as s:
        ticket = await s.get(Ticket, tid)
        ticket.awaiting = "user"
        ticket.last_activity_at = utcnow() - timedelta(hours=73)
        await s.commit()
    await TicketAutoCloseWorker(h.ctx).tick()
    async with h.ctx.sessionmaker() as s:
        ticket = await s.get(Ticket, tid)
        assert ticket.status == TicketStatus.CLOSED and ticket.close_reason == "auto"
    assert any(
        isinstance(r, SendMessage) and r.chat_id == USER_TG and "closed automatically" in r.text
        for r in h.session.requests
    )


async def test_ticket_notifications_respect_toggle(h):
    async with h.ctx.sessionmaker() as s:
        await SettingsService(s, h.ctx.config).set("notify_tickets", False)
        await s.commit()
    await h.click(USER_TG, TkCb(a="cat", cat="other"))
    reqs = await h.send(USER_TG, "quiet ticket")
    assert not any(isinstance(r, SendMessage) and r.chat_id == h.ctx.config.staff_chat_id for r in reqs)


def test_verify_json_roundtrip():
    from datetime import UTC, datetime

    from app.bot.routers.support_staff import _transfer_from_json, _transfer_to_json
    from app.payments.base import IncomingTransfer

    tr = IncomingTransfer("trc20", "tx", "s", TRC20_ADDR, Decimal("1.5"), datetime.now(UTC), token_contract=USDT_TRC20)
    back = _transfer_from_json(json.loads(json.dumps(_transfer_to_json(tr))))
    assert back.amount == tr.amount and back.block_time == tr.block_time and back.token_contract == USDT_TRC20
