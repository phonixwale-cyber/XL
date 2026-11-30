"""Handler tests: customer commands, menu buttons, catalog, order flow (mocked Bot session)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery, EditMessageReplyMarkup, EditMessageText, SendMessage, SetMyCommands
from sqlalchemy import func, select

from app.bot.callbacks import CatCb, DepCb, MenuCb, MyOrdCb, OrdCb, SvcCb
from app.bot.texts import t
from app.db.enums import OrderStatus, Role
from app.db.models import BalanceLedger, Order, User
from app.services.catalog import platform_key
from app.services.settings import SettingsService
from tests.conftest import OWNER_TG, USER_TG, create_service, create_user
from tests.harness import markup_data, texts_of


async def test_start_creates_user_and_shows_welcome(h):
    reqs = await h.send(USER_TG, "/start")
    texts = texts_of(reqs)
    assert any("Welcome" in x for x in texts)
    sent = next(r for r in reqs if isinstance(r, SendMessage))
    assert sent.reply_markup is not None and sent.reply_markup.keyboard[0][0].text == t("btn_new_order")
    async with h.ctx.sessionmaker() as s:
        user = (await s.execute(select(User).where(User.tg_id == USER_TG))).scalar_one()
        assert user.role == Role.USER


async def test_start_owner_gets_owner_role(h):
    await h.send(OWNER_TG, "/start")
    async with h.ctx.sessionmaker() as s:
        owner = (await s.execute(select(User).where(User.tg_id == OWNER_TG))).scalar_one()
        assert owner.role == Role.OWNER


async def test_start_custom_welcome_and_referral_deeplink(h):
    await h.send(OWNER_TG, "/start")
    async with h.ctx.sessionmaker() as s:
        await SettingsService(s, h.ctx.config).set("welcome_text", "Hi <b>{name}</b>!")
        await s.commit()
    text = await h.send_text(USER_TG, f"/start ref_{OWNER_TG}")
    assert "Hi <b>Name4000</b>!" in text
    async with h.ctx.sessionmaker() as s:
        user = (await s.execute(select(User).where(User.tg_id == USER_TG))).scalar_one()
        owner = (await s.execute(select(User).where(User.tg_id == OWNER_TG))).scalar_one()
        assert user.referrer_id == owner.id
    # a second start with another ref doesn't change the referrer; self-referral ignored
    await h.send(USER_TG, f"/start ref_{USER_TG}")
    async with h.ctx.sessionmaker() as s:
        user = (await s.execute(select(User).where(User.tg_id == USER_TG))).scalar_one()
        assert user.referrer_id == owner.id


async def test_ticket_deeplink_for_non_staff_is_refused(h):
    text = await h.send_text(USER_TG, "/start ticket_5")
    assert t("staff_ticket_deeplink_only") in text


@pytest.mark.parametrize("command", ["/menu"])
async def test_menu(h, command):
    assert t("main_menu") in await h.send_text(USER_TG, command)


async def test_help_command_and_button(h):
    assert "How it works" in await h.send_text(USER_TG, "/help")
    reqs = await h.send(USER_TG, t("btn_help"))
    assert "How it works" in "".join(texts_of(reqs))
    assert MenuCb(a="faq").pack() in markup_data(reqs)


async def test_help_faq_profile_callbacks(h):
    await h.send(USER_TG, "/start")
    assert "FAQ" in await h.click_text(USER_TG, MenuCb(a="faq"))
    assert "How it works" in await h.click_text(USER_TG, MenuCb(a="help"))
    assert "Profile" in await h.click_text(USER_TG, MenuCb(a="profile"))
    assert t("main_menu") in await h.click_text(USER_TG, MenuCb(a="home"))


async def test_referral_callback_disabled_and_enabled(h):
    await h.send(USER_TG, "/start")
    assert t("referral_disabled") in await h.click_text(USER_TG, MenuCb(a="ref"))
    async with h.ctx.sessionmaker() as s:
        await SettingsService(s, h.ctx.config).set("referral_enabled", True)
        await s.commit()
    text = await h.click_text(USER_TG, MenuCb(a="ref"))
    assert f"https://t.me/testbot?start=ref_{USER_TG}" in text and "5%" in text
    reqs = await h.send(USER_TG, t("btn_help"))
    assert MenuCb(a="ref").pack() in markup_data(reqs)


async def test_balance_command_and_button(h):
    async with h.ctx.sessionmaker() as s:
        await create_user(s, USER_TG, balance="12.5")
    assert "$12.50" in await h.send_text(USER_TG, "/balance")
    assert "$12.50" in await h.send_text(USER_TG, t("btn_balance"))


async def test_profile_button_lists_deposits(h):
    from app.db.enums import LedgerType
    from app.services.wallet import WalletService

    async with h.ctx.sessionmaker() as s:
        user = await create_user(s, USER_TG)
        await WalletService(s).credit(user.id, Decimal(7), LedgerType.DEPOSIT, reference="manual")
        await s.commit()
    text = await h.send_text(USER_TG, t("btn_profile"))
    assert "Last deposits" in text and "$7.00" in text and "manual" in text


async def test_cancel_without_state(h):
    assert t("nothing_to_cancel") in await h.send_text(USER_TG, "/cancel")


async def test_unknown_text_gets_hint(h):
    assert t("unknown_input") in await h.send_text(USER_TG, "blah blah")


async def test_unsupported_message_type_gets_hint(h):
    reqs = await h.send(USER_TG, sticker=True)
    assert t("unknown_input") in "".join(texts_of(reqs))


async def test_group_messages_are_ignored(h):
    reqs = await h.send(USER_TG, "/start", chat_id=-100555, chat_type="supergroup")
    assert reqs == []
    reqs = await h.click(USER_TG, MenuCb(a="help"), chat_type="supergroup")
    assert all(isinstance(r, AnswerCallbackQuery) for r in reqs)


async def test_expired_unknown_callback(h):
    reqs = await h.click(USER_TG, "garbage:data")
    assert t("expired_button") in "".join(texts_of(reqs))


# ------------------------------------------------------------------ catalog
async def test_catalog_empty(h):
    assert t("catalog_empty") in await h.send_text(USER_TG, "/new")


async def test_catalog_navigation(h):
    async with h.ctx.sessionmaker() as s:
        svc = await create_service(s, rate="100", name="Instagram Followers HQ")
    for cmd in ("/new", "/services", t("btn_new_order")):
        reqs = await h.send(USER_TG, cmd)
        assert t("catalog_platforms") in "".join(texts_of(reqs))
        assert CatCb(a="c", plat=platform_key("Instagram")).pack() in markup_data(reqs)
    reqs = await h.click(USER_TG, CatCb(a="c", plat=platform_key("Instagram")))
    assert "Instagram" in "".join(texts_of(reqs))
    assert CatCb(a="l", cat=svc.category_id).pack() in markup_data(reqs)
    reqs = await h.click(USER_TG, CatCb(a="l", cat=svc.category_id))
    text = "".join(texts_of(reqs))
    assert "Followers" in text
    joined = " ".join(
        b.text for r in reqs for row in getattr(getattr(r, "reply_markup", None), "inline_keyboard", []) for b in row
    )
    assert "$1.875/1000" in joined  # 100 INR / 80 * 1.5 per 1000 (4 decimals)
    text = await h.click_text(USER_TG, SvcCb(a="v", id=svc.id))
    assert "Min / Max: 100 – 10000" in text and "Refill: available" in text and f"<code>{svc.id}</code>" in text
    assert t("catalog_platforms") in await h.click_text(USER_TG, CatCb(a="p"))
    assert t("catalog_platforms") in await h.click_text(USER_TG, MenuCb(a="catalog"))


async def test_catalog_stale_buttons(h):
    async with h.ctx.sessionmaker() as s:
        hidden = await create_service(s, enabled=False)
    assert t("expired_button") in await h.click_text(USER_TG, CatCb(a="c", plat="deadbeef"))
    assert t("expired_button") in await h.click_text(USER_TG, CatCb(a="l", cat=9999))
    assert t("service_unavailable") in await h.click_text(USER_TG, SvcCb(a="v", id=hidden.id))
    assert t("service_unavailable") in await h.click_text(USER_TG, SvcCb(a="o", id=hidden.id))


async def test_catalog_pagination(h):
    async with h.ctx.sessionmaker() as s:
        for i in range(10):
            last = await create_service(s, provider_id=200 + i, name=f"Instagram Followers {i}")
    reqs = await h.click(USER_TG, CatCb(a="l", cat=last.category_id))
    data = markup_data(reqs)
    assert CatCb(a="l", cat=last.category_id, page=1).pack() in data
    reqs = await h.click(USER_TG, CatCb(a="l", cat=last.category_id, page=1))
    assert CatCb(a="l", cat=last.category_id, page=0).pack() in markup_data(reqs)


async def test_search_by_keyword_and_id(h):
    async with h.ctx.sessionmaker() as s:
        svc = await create_service(s, name="Instagram Followers HQ")
    assert t("search_prompt") in await h.click_text(USER_TG, CatCb(a="s"))
    reqs = await h.send(USER_TG, "followers")
    assert "Results" in "".join(texts_of(reqs)) and SvcCb(a="v", id=svc.id).pack() in markup_data(reqs)
    await h.click(USER_TG, CatCb(a="s"))
    assert "Service ID" in await h.send_text(USER_TG, str(svc.id))
    await h.click(USER_TG, CatCb(a="s"))
    assert "Nothing found" in await h.send_text(USER_TG, "zzzz")
    assert t("search_too_long") in await h.send_text(USER_TG, "x" * 101)


# ------------------------------------------------------------------ order flow
async def _start_order(h, svc_id: int) -> None:
    text = await h.click_text(USER_TG, SvcCb(a="o", id=svc_id))
    assert "Send the link" in text


async def test_full_order_flow(h):
    async with h.ctx.sessionmaker() as s:
        await create_user(s, USER_TG, balance="10")
        svc = await create_service(s, rate="100")
    await _start_order(h, svc.id)
    assert t("order_bad_link") in await h.send_text(USER_TG, "not a link")
    assert "quantity" in await h.send_text(USER_TG, "https://instagram.com/someone")
    assert "whole number" in await h.send_text(USER_TG, "50")
    reqs = await h.send(USER_TG, "1000")
    text = "".join(texts_of(reqs))
    assert "Total: $1.88" in text and "Balance after order: $8.12" in text
    confirm = next(d for d in markup_data(reqs) if d.startswith("o:cf:"))
    reqs = await h.click(USER_TG, confirm)
    assert any(isinstance(r, EditMessageReplyMarkup) and r.reply_markup is None for r in reqs)
    text = "".join(texts_of(reqs))
    assert "Order #1 placed" in text and "$8.12" in text
    async with h.ctx.sessionmaker() as s:
        order = await s.get(Order, 1)
        assert order is not None and order.status == OrderStatus.QUEUED and order.charge == Decimal("1.88")
        user = (await s.execute(select(User).where(User.tg_id == USER_TG))).scalar_one()
        assert user.balance == Decimal("8.12")
        ledger = (await s.execute(select(BalanceLedger).where(BalanceLedger.reference == "order:1"))).scalar_one()
        assert ledger.amount == Decimal("-1.88")


async def test_double_tap_confirm_creates_one_order(h):
    async with h.ctx.sessionmaker() as s:
        await create_user(s, USER_TG, balance="10")
        svc = await create_service(s)
    await _start_order(h, svc.id)
    await h.send(USER_TG, "https://instagram.com/x")
    reqs = await h.send(USER_TG, "1000")
    confirm = next(d for d in markup_data(reqs) if d.startswith("o:cf:"))
    await h.click(USER_TG, confirm)
    second = await h.click_text(USER_TG, confirm)
    assert t("order_already_processed") in second
    async with h.ctx.sessionmaker() as s:
        assert await s.scalar(select(func.count(Order.id))) == 1


async def test_concurrent_double_tap(h):
    import asyncio

    async with h.ctx.sessionmaker() as s:
        await create_user(s, USER_TG, balance="10")
        svc = await create_service(s)
    await _start_order(h, svc.id)
    await h.send(USER_TG, "https://instagram.com/x")
    reqs = await h.send(USER_TG, "1000")
    confirm = next(d for d in markup_data(reqs) if d.startswith("o:cf:"))
    await asyncio.gather(h.click(USER_TG, confirm), h.click(USER_TG, confirm))
    async with h.ctx.sessionmaker() as s:
        assert await s.scalar(select(func.count(Order.id))) == 1


async def test_order_insufficient_balance_shows_shortfall(h):
    async with h.ctx.sessionmaker() as s:
        await create_user(s, USER_TG, balance="1")
        svc = await create_service(s)
    await _start_order(h, svc.id)
    await h.send(USER_TG, "@someuser")
    reqs = await h.send(USER_TG, "1000")
    text = "".join(texts_of(reqs))
    assert "Missing: <b>$0.88</b>" in text
    assert DepCb(a="menu").pack() in markup_data(reqs)


async def test_order_cancel_button(h):
    async with h.ctx.sessionmaker() as s:
        await create_user(s, USER_TG, balance="10")
        svc = await create_service(s)
    await _start_order(h, svc.id)
    await h.send(USER_TG, "t.me/channel")
    reqs = await h.send(USER_TG, "1000")
    tok = next(d for d in markup_data(reqs) if d.startswith("o:cx:"))
    assert t("order_cancelled") in await h.click_text(USER_TG, tok)
    confirm = tok.replace("o:cx:", "o:cf:")
    assert t("order_already_processed") in await h.click_text(USER_TG, confirm)


async def test_order_price_change_reconfirm(h):
    async with h.ctx.sessionmaker() as s:
        await create_user(s, USER_TG, balance="10")
        svc = await create_service(s)
    await _start_order(h, svc.id)
    await h.send(USER_TG, "https://x.com/a")
    reqs = await h.send(USER_TG, "1000")
    confirm = next(d for d in markup_data(reqs) if d.startswith("o:cf:"))
    async with h.ctx.sessionmaker() as s:
        await SettingsService(s, h.ctx.config).set_decimal("margin_percent", Decimal(100))
        await s.commit()
    reqs = await h.click(USER_TG, confirm)
    text = "".join(texts_of(reqs))
    assert "price has changed" in text and "Total: $2.50" in text
    new_confirm = next(d for d in markup_data(reqs) if d.startswith("o:cf:"))
    assert "Order #1 placed" in await h.click_text(USER_TG, new_confirm)


async def test_order_paused_and_loss_guard(h):
    async with h.ctx.sessionmaker() as s:
        await create_user(s, USER_TG, balance="10")
        svc = await create_service(s)
        await SettingsService(s, h.ctx.config).set("ordering_paused", {"reason": "provider_funds"})
        await s.commit()
    await _start_order(h, svc.id)
    await h.send(USER_TG, "https://x.com/a")
    reqs = await h.send(USER_TG, "1000")
    confirm = next(d for d in markup_data(reqs) if d.startswith("o:cf:"))
    assert t("ordering_paused") in await h.click_text(USER_TG, confirm)
    # loss guard: margin 0 -> blocked at the quantity step, owner alerted
    async with h.ctx.sessionmaker() as s:
        st = SettingsService(s, h.ctx.config)
        await st.resume_ordering()
        await st.set_decimal("margin_percent", Decimal(0))
        await s.commit()
    await _start_order(h, svc.id)
    await h.send(USER_TG, "https://x.com/a")
    reqs = await h.send(USER_TG, "1000")
    assert t("order_unavailable") in "".join(texts_of(reqs))
    assert any(isinstance(r, SendMessage) and r.chat_id == OWNER_TG and "below cost" in r.text for r in reqs)


async def test_order_without_fx_is_blocked(h):
    async with h.ctx.sessionmaker() as s:
        await create_user(s, USER_TG, balance="10")
        svc = await create_service(s)
        await SettingsService(s, h.ctx.config).delete("fx_auto")
        await s.commit()
    await _start_order(h, svc.id)
    assert t("order_unavailable") in await h.send_text(USER_TG, "https://x.com/a")


async def test_order_confirm_stale_state(h):
    async with h.ctx.sessionmaker() as s:
        await create_user(s, USER_TG, balance="10")
        svc = await create_service(s)
    await _start_order(h, svc.id)
    await h.send(USER_TG, "https://x.com/a")
    reqs = await h.send(USER_TG, "1000")
    confirm = next(d for d in markup_data(reqs) if d.startswith("o:cf:"))
    await h.send(USER_TG, "/cancel")
    assert t("expired_button") in await h.click_text(USER_TG, confirm)


async def test_service_disappears_mid_flow(h):
    async with h.ctx.sessionmaker() as s:
        await create_user(s, USER_TG, balance="10")
        svc = await create_service(s)
    await _start_order(h, svc.id)
    async with h.ctx.sessionmaker() as s:
        from app.db.models import ShopService

        row = await s.get(ShopService, svc.id)
        row.enabled = False
        await s.commit()
    assert t("service_unavailable") in await h.send_text(USER_TG, "https://x.com/a")


@pytest.mark.parametrize(
    ("setup", "text_in"),
    [
        ("link", "send the link as text"),
        ("quantity", "quantity as a whole number"),
        ("confirm", t("use_buttons")),
    ],
)
async def test_unexpected_input_in_order_flow_reprompts(h, setup, text_in):
    async with h.ctx.sessionmaker() as s:
        await create_user(s, USER_TG, balance="10")
        svc = await create_service(s)
    await _start_order(h, svc.id)
    if setup in ("quantity", "confirm"):
        await h.send(USER_TG, "https://x.com/a")
    if setup == "confirm":
        await h.send(USER_TG, "1000")
    reqs = await h.send(USER_TG, sticker=True)
    assert text_in in "".join(texts_of(reqs))


async def test_menu_button_works_inside_flow(h):
    async with h.ctx.sessionmaker() as s:
        await create_user(s, USER_TG, balance="3")
        svc = await create_service(s)
    await _start_order(h, svc.id)
    assert "$3.00" in await h.send_text(USER_TG, t("btn_balance"))
    # the flow was cleared: plain text is now "unknown input"
    assert t("unknown_input") in await h.send_text(USER_TG, "https://x.com/a")


# ------------------------------------------------------------------ my orders
async def _make_order(h, status: OrderStatus = OrderStatus.PROCESSING, provider_id: int | None = 777) -> int:
    from app.services.orders import OrderService

    async with h.ctx.sessionmaker() as s:
        user = await create_user(s, USER_TG, balance="10")
        svc = await create_service(s)
        order = await OrderService(s, h.ctx.config, h.ctx.fx).place(user, svc.id, "https://x.com/a", 1000, None)
        order.status = status
        order.provider_order_id = provider_id
        await s.commit()
        return order.id


async def test_my_orders_list_detail_and_order_command(h):
    assert t("orders_empty") in await h.send_text(USER_TG, "/orders")
    oid = await _make_order(h)
    reqs = await h.send(USER_TG, t("btn_orders"))
    assert f"#{oid}" in " ".join(texts_of(reqs)) or MyOrdCb(a="v", id=oid).pack() in markup_data(reqs)
    assert MyOrdCb(a="v", id=oid).pack() in markup_data(reqs)
    assert f"Order #{oid}" in await h.click_text(USER_TG, MyOrdCb(a="v", id=oid))
    assert "Your orders" in await h.click_text(USER_TG, MyOrdCb(a="l"))
    assert f"Order #{oid}" in await h.send_text(USER_TG, f"/order {oid}")
    assert t("order_usage") in await h.send_text(USER_TG, "/order abc")
    assert t("order_not_found") in await h.send_text(USER_TG, "/order 999")


async def test_orders_of_others_are_hidden(h):
    oid = await _make_order(h)
    async with h.ctx.sessionmaker() as s:
        await create_user(s, 5555)
    assert t("order_not_found") in await h.send_text(5555, f"/order {oid}")
    assert t("order_not_found") in await h.click_text(5555, MyOrdCb(a="v", id=oid))
    assert t("order_not_found") in await h.click_text(5555, MyOrdCb(a="r", id=oid))
    assert t("order_not_found") in await h.click_text(5555, MyOrdCb(a="rf", id=oid))


async def test_order_refresh_rate_limited_and_applies_status(h):
    import httpx
    import respx

    oid = await _make_order(h)
    with respx.mock:
        respx.post(h.ctx.config.smmfree_api_url).mock(
            return_value=httpx.Response(
                200,
                json={"status": "Completed", "charge": "100", "start_count": "5", "remains": "0", "currency": "INR"},
            )
        )
        reqs = await h.click(USER_TG, MyOrdCb(a="r", id=oid))
    texts = "".join(texts_of(reqs))
    assert t("order_refreshed") in texts and "Completed" in texts
    assert any(isinstance(r, SendMessage) and "completed" in r.text for r in reqs)
    assert t("order_refresh_later") in await h.click_text(USER_TG, MyOrdCb(a="r", id=oid))


async def test_refill_and_cancel_requests_open_tickets(h):
    oid = await _make_order(h)
    reqs = await h.click(USER_TG, MyOrdCb(a="rf", id=oid))
    assert "Ticket #1 created" in "".join(texts_of(reqs))
    assert any(isinstance(r, SendMessage) and r.chat_id == h.ctx.config.staff_chat_id for r in reqs)
    assert t("ticket_rate_limited") in await h.click_text(USER_TG, MyOrdCb(a="cn", id=oid))
    await h.ctx.redis.delete(f"ticket_rl:{1}")
    async with h.ctx.sessionmaker() as s:
        user = (await s.execute(select(User).where(User.tg_id == USER_TG))).scalar_one()
    await h.ctx.redis.delete(f"ticket_rl:{user.id}")
    assert "Ticket #2 created" in await h.click_text(USER_TG, MyOrdCb(a="cn", id=oid))


async def test_edit_failure_falls_back_to_new_message(h):
    async with h.ctx.sessionmaker() as s:
        await create_service(s)
    h.session.fail_next(
        TelegramBadRequest(method=None, message="Bad Request: there is no text in the message to edit"), EditMessageText
    )
    reqs = await h.click(USER_TG, CatCb(a="p"))
    assert any(isinstance(r, SendMessage) and t("catalog_platforms") in r.text for r in reqs)


async def test_photo_message_callback_sends_new_message(h):
    reqs = await h.click(USER_TG, MenuCb(a="help"), photo_message=True)
    assert any(isinstance(r, SendMessage) for r in reqs)


async def test_set_commands_helpers(h):
    from app.bot.commands import set_default_commands, set_staff_commands

    await set_default_commands(h.bot)
    await set_staff_commands(h.bot, 1, Role.SUPPORT)
    await set_staff_commands(h.bot, 2, Role.ADMIN)
    await set_staff_commands(h.bot, 3, Role.USER)
    cmds = [r for r in h.session.requests if isinstance(r, SetMyCommands)]
    assert len(cmds) == 3
    assert "admin" in [c.command for c in cmds[2].commands] and "audit" in [c.command for c in cmds[2].commands]
    h.session.fail_next(TelegramBadRequest(method=None, message="chat not found"))
    await set_staff_commands(h.bot, 4, Role.ADMIN)  # swallowed


async def test_confirm_button_data_fits(h):
    data = OrdCb(a="cf", tok="A" * 8).pack()
    assert len(data.encode()) <= 64


async def test_ban_and_maintenance(h):
    async with h.ctx.sessionmaker() as s:
        user = await create_user(s, USER_TG)
        user.is_banned = True
        user.ban_reason = "spam"
        await s.commit()
    text = await h.send_text(USER_TG, "/start")
    assert "blocked" in text and "spam" in text
    reqs = await h.click(USER_TG, MenuCb(a="help"))
    assert any(isinstance(r, AnswerCallbackQuery) and r.show_alert for r in reqs)
    async with h.ctx.sessionmaker() as s:
        u = await s.get(User, user.id)
        u.is_banned = False
        await SettingsService(s, h.ctx.config).set("maintenance", True)
        await s.commit()
    assert t("maintenance") in await h.send_text(USER_TG, "/start")
    # owner keeps access during maintenance
    assert "Welcome" in await h.send_text(OWNER_TG, "/start")
