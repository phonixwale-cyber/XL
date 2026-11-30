"""Handler tests: admin panel — every button, inputs, role checks, broadcast, exports, settings, staff."""

from __future__ import annotations

import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import respx
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendDocument, SendMessage, SendPhoto
from sqlalchemy import select

from app.bot.callbacks import AdmCb
from app.bot.texts import t
from app.db.enums import BroadcastStatus, InvoiceStatus, LedgerType, OrderStatus, Role, TransferStatus
from app.db.models import AdminAuditLog, Broadcast, Category, ChainTransfer, Order, ShopService, User
from app.payments.base import IncomingTransfer
from app.payments.processor import PaymentProcessor
from app.services.catalog import platform_key
from app.services.orders import OrderService
from app.services.settings import SettingsService
from app.utils.timeutil import utcnow
from app.workers.misc import BroadcastWorker, DailyReportWorker, HeartbeatWorker, seconds_until
from tests.conftest import ADMIN_TG, OWNER_TG, SUPPORT_TG, TRC20_ADDR, USER_TG, create_service, create_user
from tests.harness import markup_data, texts_of

URL = "https://smmfree.test/api/v2"


async def seed(h) -> dict[str, int]:
    """Users of every role, a service, orders in several states, an unmatched transfer, a broadcast."""
    async with h.ctx.sessionmaker() as s:
        owner = await create_user(s, OWNER_TG, role=Role.OWNER)
        await create_user(s, ADMIN_TG, role=Role.ADMIN)
        await create_user(s, SUPPORT_TG, role=Role.SUPPORT)
        user = await create_user(s, USER_TG, balance="50")
        svc = await create_service(s, rate="100")
        service = OrderService(s, h.ctx.config, h.ctx.fx)
        processing = await service.place(user, svc.id, "https://x.com/a", 1000, None)
        processing.status = OrderStatus.PROCESSING
        processing.provider_order_id = 4242
        uncertain = await service.place(user, svc.id, "https://x.com/b", 1000, None)
        uncertain.status = OrderStatus.UNCERTAIN
        completed = await service.place(user, svc.id, "https://x.com/c", 1000, None)
        completed.status = OrderStatus.COMPLETED
        await s.commit()
        tr = IncomingTransfer(
            "trc20",
            "unmatched-tx",
            "x:1",
            TRC20_ADDR,
            Decimal("7.77"),
            utcnow(),
            token_contract=h.ctx.networks["trc20"].contract,
        )
        outcome = await PaymentProcessor(s, h.ctx.config, h.ctx.fx, h.ctx.prices).process(h.ctx.networks["trc20"], tr)
        bc = Broadcast(created_by_id=owner.id, text="hello", status=BroadcastStatus.RUNNING, total=1)
        s.add(bc)
        await s.commit()
        return {
            "user": user.id,
            "svc": svc.id,
            "cat": svc.category_id,
            "processing": processing.id,
            "uncertain": uncertain.id,
            "completed": completed.id,
            "transfer": outcome.transfer_id,
            "broadcast": bc.id,
            "owner": owner.id,
        }


def all_buttons(ids: dict[str, int]) -> list[AdmCb]:
    plat = platform_key("Instagram")
    return [
        AdmCb(s="m"),
        AdmCb(s="dash"),
        AdmCb(s="dash", a="r"),
        AdmCb(s="au"),
        AdmCb(s="au", a="chk"),
        # pricing
        AdmCb(s="pr"),
        AdmCb(s="pr", a="gm"),
        AdmCb(s="pr", a="mp"),
        AdmCb(s="pr", a="mc"),
        AdmCb(s="pr", a="fxr"),
        AdmCb(s="pr", a="pv"),
        AdmCb(s="pr", a="cats"),
        AdmCb(s="pr", a="cat", id=ids["cat"]),
        AdmCb(s="pr", a="fxm"),
        AdmCb(s="pr", a="fxu"),
        AdmCb(s="pr", a="rst"),
        AdmCb(s="pr", a="rsty"),
        # services
        AdmCb(s="sv"),
        AdmCb(s="sv", a="plats"),
        AdmCb(s="sv", a="cats", v=plat),
        AdmCb(s="sv", a="cat", id=ids["cat"]),
        AdmCb(s="sv", a="catt", id=ids["cat"]),
        AdmCb(s="sv", a="catn", id=ids["cat"]),
        AdmCb(s="sv", a="catm", id=ids["cat"]),
        AdmCb(s="sv", a="catp", id=ids["cat"]),
        AdmCb(s="sv", a="list", id=ids["cat"]),
        AdmCb(s="sv", a="svc", id=ids["svc"]),
        AdmCb(s="sv", a="tog", id=ids["svc"]),
        AdmCb(s="sv", a="ren", id=ids["svc"]),
        AdmCb(s="sv", a="desc", id=ids["svc"]),
        AdmCb(s="sv", a="mrg", id=ids["svc"]),
        AdmCb(s="sv", a="min", id=ids["svc"]),
        AdmCb(s="sv", a="max", id=ids["svc"]),
        AdmCb(s="sv", a="move", id=ids["svc"]),
        AdmCb(s="sv", a="find"),
        AdmCb(s="sv", a="chg"),
        AdmCb(s="sv", a="sync"),
        # users
        AdmCb(s="us"),
        AdmCb(s="us", a="find"),
        AdmCb(s="us", a="card", id=ids["user"]),
        AdmCb(s="us", a="ords", id=ids["user"]),
        AdmCb(s="us", a="deps", id=ids["user"]),
        AdmCb(s="us", a="tks", id=ids["user"]),
        AdmCb(s="us", a="led", id=ids["user"]),
        AdmCb(s="us", a="add", id=ids["user"]),
        AdmCb(s="us", a="sub", id=ids["user"]),
        AdmCb(s="us", a="ban", id=ids["user"]),
        AdmCb(s="us", a="unban", id=ids["user"]),
        AdmCb(s="us", a="msg", id=ids["user"]),
        AdmCb(s="us", a="note", id=ids["user"]),
        AdmCb(s="us", a="exp", v="users"),
        AdmCb(s="us", a="exp", v="orders"),
        AdmCb(s="us", a="exp", v="deposits"),
        AdmCb(s="us", a="exp", v="ledger"),
        # orders
        AdmCb(s="or"),
        AdmCb(s="or", a="find"),
        AdmCb(s="or", a="card", id=ids["processing"]),
        AdmCb(s="or", a="unc"),
        AdmCb(s="or", a="rec"),
        AdmCb(s="or", a="ref", id=ids["processing"]),
        AdmCb(s="or", a="rff", id=ids["completed"]),
        AdmCb(s="or", a="rffy", id=ids["completed"]),
        AdmCb(s="or", a="rfp", id=ids["processing"]),
        AdmCb(s="or", a="unp", id=ids["uncertain"]),
        AdmCb(s="or", a="upl", id=ids["uncertain"]),
        AdmCb(s="or", a="unpy", id=ids["uncertain"]),
        # payments
        AdmCb(s="py"),
        AdmCb(s="py", a="min"),
        AdmCb(s="py", a="exp"),
        AdmCb(s="py", a="rec"),
        AdmCb(s="py", a="um"),
        AdmCb(s="py", a="umc", id=ids["transfer"]),
        AdmCb(s="py", a="umcr", id=ids["transfer"]),
        AdmCb(s="py", a="umig", id=ids["transfer"]),
        AdmCb(s="py", a="daily"),
        # broadcast
        AdmCb(s="bc"),
        AdmCb(s="bc", a="new"),
        AdmCb(s="bc", a="nobtn"),
        AdmCb(s="bc", a="go"),
        AdmCb(s="bc", a="stop", id=ids["broadcast"]),
        # settings
        AdmCb(s="se"),
        AdmCb(s="se", a="mnt"),
        AdmCb(s="se", a="ref"),
        AdmCb(s="se", a="nt", v="deposits"),
        AdmCb(s="se", a="nt", v="orders"),
        AdmCb(s="se", a="nt", v="tickets"),
        AdmCb(s="se", a="resume"),
        AdmCb(s="se", a="wel"),
        AdmCb(s="se", a="hlp"),
        AdmCb(s="se", a="faq"),
        AdmCb(s="se", a="refp"),
        AdmCb(s="se", a="low"),
        AdmCb(s="se", a="acl"),
        AdmCb(s="se", a="staff"),
        AdmCb(s="se", a="sta"),
        AdmCb(s="se", a="sts"),
        AdmCb(s="se", a="strm", id=ids["user"]),
    ]


def test_button_list_covers_every_admin_callback_in_code():
    """Every AdmCb(s=..., a=...) constructed anywhere in app/ appears in the button test list."""
    found: set[tuple[str, str]] = set()
    for path in Path("app").rglob("*.py"):
        for m in re.finditer(r'AdmCb\(s="(\w+)"(?:,\s*a="(\w*)")?', path.read_text()):
            found.add((m.group(1), m.group(2) or ""))
        for m in re.finditer(r'AdmCb\(s="(\w+)",\s*a=callback_data\.a \+ "y"', path.read_text()):
            found.add((m.group(1), "rffy"))
    # prompt dictionaries (PROMPTS / SVC_PROMPTS / CAT_PROMPTS) are keyed by action
    tested = {
        (b.s, b.a)
        for b in all_buttons(
            dict.fromkeys(
                ["user", "svc", "cat", "processing", "uncertain", "completed", "transfer", "broadcast", "owner"], 1
            )
        )
    }
    missing = found - tested
    assert not missing, f"untested admin buttons: {sorted(missing)}"


async def test_every_admin_button_responds_for_owner(h):
    ids = await seed(h)
    with respx.mock:
        respx.post(URL).mock(
            side_effect=lambda req: httpx.Response(
                200,
                json={"status": "In progress", "remains": "10", "charge": "1", "currency": "INR"}
                if "action=status" in req.content.decode()
                else [{"service": 101, "name": "Instagram Followers HQ", "rate": "100", "min": "100", "max": "10000"}],
            )
        )
        for button in all_buttons(ids):
            reqs = await h.click(OWNER_TG, button)
            texts = texts_of(reqs)
            assert reqs, f"no response for {button.pack()}"
            assert t("error_generic")[:30] not in " ".join(texts), f"error for {button.pack()}"
            assert t("access_denied") not in texts, f"denied for {button.pack()}"
            await h.send(OWNER_TG, "/cancel")


@pytest.mark.parametrize(
    "button",
    [
        AdmCb(s="m"),
        AdmCb(s="dash"),
        AdmCb(s="pr"),
        AdmCb(s="pr", a="rsty"),
        AdmCb(s="sv", a="sync"),
        AdmCb(s="us", a="add", id=1),
        AdmCb(s="us", a="exp", v="users"),
        AdmCb(s="or", a="rffy", id=1),
        AdmCb(s="py", a="umcr", id=1),
        AdmCb(s="bc", a="go"),
        AdmCb(s="se", a="staff"),
        AdmCb(s="au", a="chk"),
    ],
)
async def test_regular_user_is_denied_admin_callbacks(h, button):
    reqs = await h.click(USER_TG, button)
    assert any(isinstance(r, AnswerCallbackQuery) and r.text == t("access_denied") and r.show_alert for r in reqs)
    assert not any(isinstance(r, SendMessage | EditMessageText) for r in reqs)


async def test_role_boundaries(h):
    ids = await seed(h)
    for cmd in ("/admin", "/audit"):
        assert t("access_denied") in await h.send_text(USER_TG, cmd)
    # support: user view + tickets only
    assert "Admin panel" in await h.send_text(SUPPORT_TG, "/admin")
    assert t("access_denied") in await h.send_text(SUPPORT_TG, "/audit")
    assert "Telegram ID" in await h.click_text(SUPPORT_TG, AdmCb(s="us", a="card", id=ids["user"]))
    reqs = await h.click(SUPPORT_TG, AdmCb(s="us", a="card", id=ids["user"]))
    assert AdmCb(s="us", a="add", id=ids["user"]).pack() not in markup_data(reqs)  # read-only
    for button in (AdmCb(s="dash"), AdmCb(s="us", a="add", id=ids["user"]), AdmCb(s="pr"), AdmCb(s="se")):
        reqs = await h.click(SUPPORT_TG, button)
        assert any(isinstance(r, AnswerCallbackQuery) and r.text == t("access_denied") for r in reqs), button
    # admin: everything except staff management
    reqs = await h.click(ADMIN_TG, AdmCb(s="se", a="staff"))
    assert any(isinstance(r, AnswerCallbackQuery) and r.text == t("adm_owner_only") for r in reqs)
    assert "Settings" in await h.click_text(ADMIN_TG, AdmCb(s="se"))
    reqs = await h.click(ADMIN_TG, AdmCb(s="se"))
    assert AdmCb(s="se", a="staff").pack() not in markup_data(reqs)


async def test_admin_menu_and_dashboard(h):
    await seed(h)
    reqs = await h.send(OWNER_TG, "/admin")
    assert AdmCb(s="dash").pack() in markup_data(reqs)
    text = await h.click_text(OWNER_TG, AdmCb(s="dash"))
    assert "Dashboard" in text and "Users: 4" in text and "Open tickets" in text and "USD/INR 80" in text


async def test_audit_command_and_ledger_check(h):
    await seed(h)
    assert t("adm_ledger_ok") in await h.send_text(OWNER_TG, "/audit")
    async with h.ctx.sessionmaker() as s:
        u = (await s.execute(select(User).where(User.tg_id == USER_TG))).scalar_one()
        u.balance = u.balance + 1
        await s.commit()
    assert "differ from the ledger" in await h.send_text(OWNER_TG, "/audit")


# ------------------------------------------------------------------ pricing inputs
async def test_pricing_inputs(h):
    ids = await seed(h)
    await h.click(OWNER_TG, AdmCb(s="pr", a="gm"))
    assert "Invalid" in await h.send_text(OWNER_TG, "abc")
    assert "Global margin: <b>60%</b>" in await h.send_text(OWNER_TG, "60")
    await h.click(OWNER_TG, AdmCb(s="pr", a="mp"))
    assert "$0.50" in await h.send_text(OWNER_TG, "0.5")
    await h.click(OWNER_TG, AdmCb(s="pr", a="mc"))
    assert "$1.00" in await h.send_text(OWNER_TG, "1")
    await h.click(OWNER_TG, AdmCb(s="pr", a="fxr"))
    assert "Invalid" in await h.send_text(OWNER_TG, "5")
    assert "FX mode: <b>manual</b>" in await h.send_text(OWNER_TG, "90")
    assert "auto" in await h.click_text(OWNER_TG, AdmCb(s="pr", a="fxm"))
    await h.click(OWNER_TG, AdmCb(s="pr", a="pv"))
    assert "Invalid" in await h.send_text(OWNER_TG, "999")
    preview = await h.send_text(OWNER_TG, str(ids["svc"]))
    assert "Cost per 1000" in preview and "Your price per 1000" in preview
    await h.click(OWNER_TG, AdmCb(s="pr", a="cat", id=ids["cat"]))
    assert t("adm_saved") in await h.send_text(OWNER_TG, "25")
    async with h.ctx.sessionmaker() as s:
        assert (await s.get(Category, ids["cat"])).margin_percent == Decimal(25)
    await h.click(OWNER_TG, AdmCb(s="pr", a="cat", id=ids["cat"]))
    await h.send(OWNER_TG, "-")
    async with h.ctx.sessionmaker() as s:
        assert (await s.get(Category, ids["cat"])).margin_percent is None
        actions = {a.action for a in (await s.execute(select(AdminAuditLog))).scalars()}
    assert {"margin_global", "min_price_per_1000", "min_order_charge", "fx_manual_rate", "margin_category"} <= actions


async def test_fx_toggle_requires_manual_rate_and_update(h):
    await seed(h)
    reqs = await h.click(OWNER_TG, AdmCb(s="pr", a="fxm"))
    assert any(isinstance(r, AnswerCallbackQuery) and r.text == t("adm_fx_set_manual_first") for r in reqs)
    reqs = await h.click(OWNER_TG, AdmCb(s="pr", a="fxu"))  # no sources configured in tests -> fails politely
    assert any(isinstance(r, AnswerCallbackQuery) and "FX update failed" in (r.text or "") for r in reqs)


# ------------------------------------------------------------------ services inputs
async def test_service_admin_edits(h):
    ids = await seed(h)
    sid = ids["svc"]
    await h.click(OWNER_TG, AdmCb(s="sv", a="ren", id=sid))
    assert "Super Followers" in await h.send_text(OWNER_TG, "Super Followers")
    await h.click(OWNER_TG, AdmCb(s="sv", a="desc", id=sid))
    assert "Real looking accounts" in await h.send_text(OWNER_TG, "Real looking accounts")
    await h.click(OWNER_TG, AdmCb(s="sv", a="min", id=sid))
    assert "Invalid" in await h.send_text(OWNER_TG, "5")
    await h.send(OWNER_TG, "200")
    await h.click(OWNER_TG, AdmCb(s="sv", a="max", id=sid))
    assert "Invalid" in await h.send_text(OWNER_TG, "150")  # below custom min
    await h.send(OWNER_TG, "5000")
    await h.click(OWNER_TG, AdmCb(s="sv", a="mrg", id=sid))
    await h.send(OWNER_TG, "70")
    await h.click(OWNER_TG, AdmCb(s="sv", a="move", id=sid))
    assert "Invalid" in await h.send_text(OWNER_TG, "no slash")
    await h.send(OWNER_TG, "TikTok / Fans")
    async with h.ctx.sessionmaker() as s:
        svc = await s.get(ShopService, sid)
        assert svc.display_name == "Super Followers" and svc.custom_min == 200 and svc.custom_max == 5000
        assert svc.margin_percent == Decimal(70) and svc.category.platform == "TikTok"
    # toggle off and on
    assert t("adm_saved") in await h.click_text(OWNER_TG, AdmCb(s="sv", a="tog", id=sid))
    async with h.ctx.sessionmaker() as s:
        assert not (await s.get(ShopService, sid)).enabled
    await h.click(OWNER_TG, AdmCb(s="sv", a="tog", id=sid))
    async with h.ctx.sessionmaker() as s:
        svc = await s.get(ShopService, sid)
        assert svc.enabled
        svc.provider_service.type = "Package"
        svc.enabled = False
        await s.commit()
    reqs = await h.click(OWNER_TG, AdmCb(s="sv", a="tog", id=sid))
    assert any(isinstance(r, AnswerCallbackQuery) and r.text == t("adm_unsupported_type") for r in reqs)


async def test_category_admin_edits_and_search(h):
    ids = await seed(h)
    await h.click(OWNER_TG, AdmCb(s="sv", a="catn", id=ids["cat"]))
    assert "Followers ⭐" in await h.send_text(OWNER_TG, "Followers ⭐")
    await h.click(OWNER_TG, AdmCb(s="sv", a="catm", id=ids["cat"]))
    await h.send(OWNER_TG, "33")
    await h.click(OWNER_TG, AdmCb(s="sv", a="catp", id=ids["cat"]))
    assert "Invalid" in await h.send_text(OWNER_TG, "bad:name")
    await h.send(OWNER_TG, "Insta")
    async with h.ctx.sessionmaker() as s:
        cat = await s.get(Category, ids["cat"])
        assert cat.display_name == "Followers ⭐" and cat.margin_percent == Decimal(33) and cat.platform == "Insta"
    await h.click(OWNER_TG, AdmCb(s="sv", a="find"))
    reqs = await h.send(OWNER_TG, "followers")
    assert AdmCb(s="sv", a="svc", id=ids["svc"]).pack() in markup_data(reqs)
    await h.click(OWNER_TG, AdmCb(s="sv", a="find"))
    assert t("adm_nothing_found") in await h.send_text(OWNER_TG, "zzzz")


@respx.mock
async def test_manual_sync_and_cooldown(h):
    await seed(h)
    respx.post(URL).mock(
        return_value=httpx.Response(
            200,
            json=[
                {"service": 101, "name": "Instagram Followers HQ", "rate": "120", "min": "100", "max": "10000"},
                {"service": 102, "name": "YouTube Views", "rate": "50", "min": "100", "max": "100000"},
            ],
        )
    )
    text = await h.click_text(OWNER_TG, AdmCb(s="sv", a="sync"))
    assert "Sync complete" in text and "1 new" in text and "1 price changes" in text
    reqs = await h.click(OWNER_TG, AdmCb(s="sv", a="sync"))
    assert any(isinstance(r, AnswerCallbackQuery) and r.text == t("adm_sync_cooldown") for r in reqs)
    assert "₹100" in await h.click_text(OWNER_TG, AdmCb(s="sv", a="chg"))


# ------------------------------------------------------------------ users
async def test_user_search_and_balance_edits(h):
    ids = await seed(h)
    await h.click(OWNER_TG, AdmCb(s="us", a="find"))
    assert "not found" in await h.send_text(OWNER_TG, "@nobody")
    assert "Telegram ID" in await h.send_text(OWNER_TG, f"@user{USER_TG}")
    await h.click(OWNER_TG, AdmCb(s="us", a="find"))
    assert "Telegram ID" in await h.send_text(OWNER_TG, f"o{ids['processing']}")
    # add balance as admin -> owners notified
    await h.click(ADMIN_TG, AdmCb(s="us", a="add", id=ids["user"]))
    assert "Invalid" in await h.send_text(ADMIN_TG, "-5")
    assert "reason" in await h.send_text(ADMIN_TG, "10")
    reqs = await h.send(ADMIN_TG, "goodwill")
    assert any(isinstance(r, SendMessage) and r.chat_id == USER_TG and "goodwill" in r.text for r in reqs)
    assert any(isinstance(r, SendMessage) and r.chat_id == OWNER_TG and "changed a balance" in r.text for r in reqs)
    # deduct too much -> refused
    await h.click(OWNER_TG, AdmCb(s="us", a="sub", id=ids["user"]))
    await h.send(OWNER_TG, "1000")
    assert "Not enough balance" in await h.send_text(OWNER_TG, "fix")
    await h.click(OWNER_TG, AdmCb(s="us", a="sub", id=ids["user"]))
    await h.send(OWNER_TG, "5")
    await h.send(OWNER_TG, "correction")
    async with h.ctx.sessionmaker() as s:
        from app.db.models import BalanceLedger
        from app.services.wallet import WalletService

        types = [
            e.type
            for e in (await s.execute(select(BalanceLedger).where(BalanceLedger.user_id == ids["user"]))).scalars()
        ]
        assert LedgerType.ADMIN_CREDIT in types and LedgerType.ADMIN_DEBIT in types
        assert await WalletService(s).audit() == []
        actions = [a.action for a in (await s.execute(select(AdminAuditLog))).scalars()]
        assert "balance_add" in actions and "balance_sub" in actions


async def test_ban_unban_message_notes_history(h):
    ids = await seed(h)
    await h.click(OWNER_TG, AdmCb(s="us", a="ban", id=ids["user"]))
    assert "banned" in await h.send_text(OWNER_TG, "fraud")
    assert "blocked" in await h.send_text(USER_TG, "/start")
    assert t("adm_unbanned_done") in await h.click_text(OWNER_TG, AdmCb(s="us", a="unban", id=ids["user"]))
    reqs = await h.click(OWNER_TG, AdmCb(s="us", a="ban", id=ids["owner"]))
    assert any(isinstance(r, AnswerCallbackQuery) and r.text == t("adm_cannot_ban_staff") for r in reqs)
    await h.click(OWNER_TG, AdmCb(s="us", a="msg", id=ids["user"]))
    reqs = await h.send(OWNER_TG, "Hello from support")
    assert any(isinstance(r, SendMessage) and r.chat_id == USER_TG and "Hello from support" in r.text for r in reqs)
    await h.click(OWNER_TG, AdmCb(s="us", a="note", id=ids["user"]))
    assert "VIP customer" in await h.send_text(OWNER_TG, "VIP customer")
    assert "Orders of" in await h.click_text(OWNER_TG, AdmCb(s="us", a="ords", id=ids["user"]))
    assert "Ledger of" in await h.click_text(OWNER_TG, AdmCb(s="us", a="led", id=ids["user"]))


async def test_exports_send_csv_documents(h):
    await seed(h)
    for kind in ("users", "orders", "deposits", "ledger"):
        reqs = await h.click(OWNER_TG, AdmCb(s="us", a="exp", v=kind))
        docs = [r for r in reqs if isinstance(r, SendDocument)]
        assert docs and docs[0].document.filename.startswith(kind)
        content = docs[0].document.data.decode("utf-8-sig")
        assert content.splitlines()[0]
    assert t("expired_button") in await h.click_text(OWNER_TG, AdmCb(s="us", a="exp", v="secrets"))


def test_csv_formula_injection_is_neutralized():
    from app.services.exports import _csv

    data = _csv(["a"], [["=HYPERLINK(1)"], ["-5"], ["@x"]]).decode("utf-8-sig")
    assert "'=HYPERLINK(1)" in data and "\n-5" in data.replace("\r", "") and "'@x" in data


# ------------------------------------------------------------------ orders
async def test_order_admin_refunds_and_uncertain(h):
    ids = await seed(h)
    await h.click(OWNER_TG, AdmCb(s="or", a="find"))
    assert "Provider order ID" in await h.send_text(OWNER_TG, f"#{ids['processing']}")
    await h.click(OWNER_TG, AdmCb(s="or", a="rfp", id=ids["processing"]))
    assert "Invalid" in await h.send_text(OWNER_TG, "100")
    reqs = await h.send(OWNER_TG, "0.50")
    assert "Refunded $0.50" in "".join(texts_of(reqs))
    assert any(isinstance(r, SendMessage) and r.chat_id == USER_TG and "refunded" in r.text for r in reqs)
    assert "Refunded $1.88" in await h.click_text(OWNER_TG, AdmCb(s="or", a="rffy", id=ids["completed"]))
    reqs = await h.click(OWNER_TG, AdmCb(s="or", a="rffy", id=ids["completed"]))
    assert any(isinstance(r, AnswerCallbackQuery) and "nothing left" in (r.text or "") for r in reqs)
    # uncertain: placed -> provider id
    await h.click(OWNER_TG, AdmCb(s="or", a="upl", id=ids["uncertain"]))
    assert "Invalid" in await h.send_text(OWNER_TG, "abc")
    await h.send(OWNER_TG, "98765")
    async with h.ctx.sessionmaker() as s:
        row = await s.get(Order, ids["uncertain"])
        assert row.status == OrderStatus.PROCESSING and row.provider_order_id == 98765
        row.status = OrderStatus.UNCERTAIN
        await s.commit()
    reqs = await h.click(OWNER_TG, AdmCb(s="or", a="unpy", id=ids["uncertain"]))
    assert any(isinstance(r, SendMessage) and r.chat_id == USER_TG and "could not be placed" in r.text for r in reqs)
    reqs = await h.click(OWNER_TG, AdmCb(s="or", a="unpy", id=ids["uncertain"]))
    assert any(isinstance(r, AnswerCallbackQuery) and r.text == t("adm_not_uncertain") for r in reqs)


@respx.mock
async def test_force_refresh(h):
    ids = await seed(h)
    respx.post(URL).mock(
        return_value=httpx.Response(
            200, json={"status": "Completed", "remains": "0", "charge": "100", "currency": "INR"}
        )
    )
    reqs = await h.click(OWNER_TG, AdmCb(s="or", a="ref", id=ids["processing"]))
    assert any(isinstance(r, SendMessage) and r.chat_id == USER_TG and "completed" in r.text for r in reqs)
    reqs = await h.click(OWNER_TG, AdmCb(s="or", a="ref", id=ids["completed"]))
    assert any(isinstance(r, AnswerCallbackQuery) and r.text == t("adm_refresh_not_possible") for r in reqs)


# ------------------------------------------------------------------ payments
async def test_payments_limits_and_unmatched_credit(h):
    ids = await seed(h)
    text = await h.click_text(OWNER_TG, AdmCb(s="py"))
    assert TRC20_ADDR in text and "Unmatched: 1" in text
    await h.click(OWNER_TG, AdmCb(s="py", a="min"))
    assert "$2.00" in await h.send_text(OWNER_TG, "2")
    await h.click(OWNER_TG, AdmCb(s="py", a="exp"))
    assert "Invalid" in await h.send_text(OWNER_TG, "1")
    assert "60 min" in await h.send_text(OWNER_TG, "60")
    await h.click(OWNER_TG, AdmCb(s="py", a="umcr", id=ids["transfer"]))
    assert "not found" in await h.send_text(OWNER_TG, "@ghost")
    assert "suggested" in await h.send_text(OWNER_TG, str(USER_TG))
    reqs = await h.send(OWNER_TG, "7.77")
    assert any(isinstance(r, SendMessage) and r.chat_id == USER_TG and "Deposit credited" in r.text for r in reqs)
    async with h.ctx.sessionmaker() as s:
        tr = await s.get(ChainTransfer, ids["transfer"])
        assert tr.status == TransferStatus.MANUALLY_CREDITED and tr.credited_amount == Decimal("7.77")
    reqs = await h.click(OWNER_TG, AdmCb(s="py", a="umcr", id=ids["transfer"]))
    assert any(isinstance(r, AnswerCallbackQuery) and r.text == t("adm_not_unmatched") for r in reqs)
    assert "Daily" in await h.click_text(OWNER_TG, AdmCb(s="py", a="daily")) or "Paid invoices" in await h.click_text(
        OWNER_TG, AdmCb(s="py", a="daily")
    )
    assert "Recent deposits" in await h.click_text(OWNER_TG, AdmCb(s="py", a="rec"))


async def test_unmatched_ignore(h):
    ids = await seed(h)
    assert t("adm_ignored") in await h.click_text(OWNER_TG, AdmCb(s="py", a="umig", id=ids["transfer"]))
    assert t("adm_unmatched_empty") in await h.click_text(OWNER_TG, AdmCb(s="py", a="um"))


# ------------------------------------------------------------------ broadcast
async def test_broadcast_flow_and_worker(h):
    ids = await seed(h)
    async with h.ctx.sessionmaker() as s:
        await s.execute(Broadcast.__table__.update().values(status=BroadcastStatus.DONE))
        await s.commit()
    await h.click(OWNER_TG, AdmCb(s="bc", a="new"))
    assert "text or a photo" in "".join(texts_of(await h.send(OWNER_TG, sticker=True)))
    assert "Optional URL button" in await h.send_text(OWNER_TG, "Big sale <today>!")
    assert "Format" in await h.send_text(OWNER_TG, "bad button")
    reqs = await h.send(OWNER_TG, "Shop | https://t.me/testbot")
    assert any(isinstance(r, SendMessage) and "Big sale &lt;today&gt;!" in r.text for r in reqs)  # escaped preview
    assert AdmCb(s="bc", a="go").pack() in markup_data(reqs)
    reqs = await h.click(OWNER_TG, AdmCb(s="bc", a="go"))
    assert "queued" in "".join(texts_of(reqs))
    async with h.ctx.sessionmaker() as s:
        bc = (await s.execute(select(Broadcast).where(Broadcast.status == BroadcastStatus.RUNNING))).scalar_one()
        assert bc.total == 4 and bc.button_url == "https://t.me/testbot"
    worker = BroadcastWorker(h.ctx)
    worker.per_message_delay = 0
    from aiogram.exceptions import TelegramForbiddenError

    h.session.fail_next(
        TelegramForbiddenError(method=None, message="Forbidden: bot was blocked by the user"), SendMessage
    )
    await worker.tick()
    await worker.tick()
    async with h.ctx.sessionmaker() as s:
        bc = await s.get(Broadcast, bc.id)
        assert bc.status == BroadcastStatus.DONE and bc.sent == 3 and bc.blocked == 1 and bc.cursor > 0
    assert any(isinstance(r, SendMessage) and "finished" in r.text for r in h.session.requests)
    assert t("expired_button") in await h.click_text(OWNER_TG, AdmCb(s="bc", a="go"))
    assert ids


async def test_broadcast_photo_preview_failure_and_stop(h):
    ids = await seed(h)
    await h.click(OWNER_TG, AdmCb(s="bc", a="new"))
    await h.send(OWNER_TG, photo=True, caption="photo caption")
    h.session.fail_next(TelegramBadRequest(method=None, message="can't parse entities"), SendPhoto)
    reqs = await h.click(OWNER_TG, AdmCb(s="bc", a="nobtn"))
    assert "Preview failed" in "".join(texts_of(reqs))
    assert t("adm_broadcast_stopped") in await h.click_text(OWNER_TG, AdmCb(s="bc", a="stop", id=ids["broadcast"]))
    assert t("not_found") in await h.click_text(OWNER_TG, AdmCb(s="bc", a="stop", id=ids["broadcast"]))


async def test_broadcast_resumes_from_cursor(h):
    ids = await seed(h)
    async with h.ctx.sessionmaker() as s:
        bc = await s.get(Broadcast, ids["broadcast"])
        bc.cursor = ids["user"]  # pretend users up to here were already sent before a restart
        await s.commit()
    worker = BroadcastWorker(h.ctx)
    worker.per_message_delay = 0
    await worker.tick()
    sent_to = {r.chat_id for r in h.session.requests if isinstance(r, SendMessage) and r.text == "hello"}
    assert USER_TG not in sent_to and OWNER_TG not in sent_to


# ------------------------------------------------------------------ settings & staff
async def test_settings_toggles_and_values(h):
    await seed(h)
    assert "Maintenance mode: ✅ on" in await h.click_text(OWNER_TG, AdmCb(s="se", a="mnt"))
    assert "Referral program: ✅ on" in await h.click_text(OWNER_TG, AdmCb(s="se", a="ref"))
    assert "deposits: ⛔ off" in await h.click_text(OWNER_TG, AdmCb(s="se", a="nt", v="deposits"))
    await h.click(OWNER_TG, AdmCb(s="se", a="refp"))
    assert "Invalid" in await h.send_text(OWNER_TG, "80")
    assert "(7%)" in await h.send_text(OWNER_TG, "7")
    await h.click(OWNER_TG, AdmCb(s="se", a="low"))
    assert "₹1000" in await h.send_text(OWNER_TG, "1000")
    await h.click(OWNER_TG, AdmCb(s="se", a="acl"))
    assert "48 h" in await h.send_text(OWNER_TG, "48")
    async with h.ctx.sessionmaker() as s:
        await SettingsService(s, h.ctx.config).pause_ordering("provider_funds")
        await s.commit()
    reqs = await h.click(OWNER_TG, AdmCb(s="se"))
    assert AdmCb(s="se", a="resume").pack() in markup_data(reqs)
    assert "▶️ active" in await h.click_text(OWNER_TG, AdmCb(s="se", a="resume"))


async def test_settings_texts_validate_html(h):
    await seed(h)
    await h.click(OWNER_TG, AdmCb(s="se", a="wel"))
    h.session.fail_next(TelegramBadRequest(method=None, message="can't parse entities"), SendMessage)
    assert "rejected the formatting" in await h.send_text(OWNER_TG, "<b>broken")
    reqs = await h.send(OWNER_TG, "Welcome to the best shop, {name}!")
    assert any(isinstance(r, SendMessage) and "Preview" in r.text for r in reqs)
    assert "best shop, Name4000" in await h.send_text(USER_TG, "/start")
    await h.click(OWNER_TG, AdmCb(s="se", a="hlp"))
    await h.send(OWNER_TG, "Custom help")
    assert "Custom help" in await h.send_text(USER_TG, "/help")
    await h.click(OWNER_TG, AdmCb(s="se", a="faq"))
    await h.send(OWNER_TG, "Custom FAQ")
    await h.click(OWNER_TG, AdmCb(s="se", a="faq"))
    await h.send(OWNER_TG, "-")  # back to default
    async with h.ctx.sessionmaker() as s:
        assert await SettingsService(s, h.ctx.config).get_str("faq_text") is None


async def test_staff_management_owner_only(h):
    ids = await seed(h)
    text = await h.click_text(OWNER_TG, AdmCb(s="se", a="staff"))
    assert "Staff" in text and str(ADMIN_TG) in text
    await h.click(OWNER_TG, AdmCb(s="se", a="sts"))
    assert "Invalid" in await h.send_text(OWNER_TG, "abc")
    assert "Invalid" in await h.send_text(OWNER_TG, str(OWNER_TG))
    reqs = await h.send(OWNER_TG, "6000")
    assert any(isinstance(r, SendMessage) and r.chat_id == 6000 and "support" in r.text for r in reqs)
    async with h.ctx.sessionmaker() as s:
        new = (await s.execute(select(User).where(User.tg_id == 6000))).scalar_one()
        assert new.role == Role.SUPPORT
    await h.click(OWNER_TG, AdmCb(s="se", a="sta"))
    await h.send(OWNER_TG, "6000")
    async with h.ctx.sessionmaker() as s:
        new = (await s.execute(select(User).where(User.tg_id == 6000))).scalar_one()
        assert new.role == Role.ADMIN
    assert t("adm_saved") in await h.click_text(OWNER_TG, AdmCb(s="se", a="strm", id=new.id))
    reqs = await h.click(OWNER_TG, AdmCb(s="se", a="strm", id=ids["owner"]))
    assert any(isinstance(r, AnswerCallbackQuery) and r.text == t("adm_cannot_remove_owner") for r in reqs)
    # admin cannot add staff even through a forged input state
    await h.ctx.redis.flushdb()
    reqs = await h.click(ADMIN_TG, AdmCb(s="se", a="sta"))
    assert any(isinstance(r, AnswerCallbackQuery) and r.text == t("adm_owner_only") for r in reqs)


# ------------------------------------------------------------------ cancel from every FSM state
CANCEL_SETUPS = [
    ("admin_input", AdmCb(s="pr", a="gm")),
    ("broadcast_content", AdmCb(s="bc", a="new")),
]


@pytest.mark.parametrize(("name", "button"), CANCEL_SETUPS)
async def test_cancel_from_admin_states(h, name, button):
    await seed(h)
    await h.click(OWNER_TG, button)
    assert t("cancelled") in await h.send_text(OWNER_TG, "/cancel"), name
    assert t("unknown_input") in await h.send_text(OWNER_TG, "55")


async def test_cancel_from_every_customer_state(h):
    from app.bot.callbacks import CatCb, DepCb, StTkCb, SvcCb, TkCb

    ids = await seed(h)
    async with h.ctx.sessionmaker() as s:
        from app.db.enums import TicketCategory
        from app.services.support import SupportService

        user = (await s.execute(select(User).where(User.tg_id == USER_TG))).scalar_one()
        ticket = await SupportService(s).create_ticket(user, TicketCategory.OTHER, text="x")
        await s.commit()
    flows = [
        (USER_TG, [CatCb(a="s")], []),
        (USER_TG, [SvcCb(a="o", id=ids["svc"])], []),
        (USER_TG, [SvcCb(a="o", id=ids["svc"])], ["https://x.com/q"]),
        (USER_TG, [SvcCb(a="o", id=ids["svc"])], ["https://x.com/q", "1000"]),
        (USER_TG, [DepCb(a="own", net="trc20")], []),
        (USER_TG, [TkCb(a="cat", cat="order")], []),
        (USER_TG, [TkCb(a="cat", cat="payment"), TkCb(a="skip")], []),
        (USER_TG, [TkCb(a="cat", cat="other")], []),
        (USER_TG, [TkCb(a="rp", id=ticket.id)], []),
        (SUPPORT_TG, [StTkCb(a="rp", id=ticket.id)], []),
        (OWNER_TG, [AdmCb(s="bc", a="new")], ["text"]),
    ]
    for tg_id, clicks, messages in flows:
        for c in clicks:
            await h.click(tg_id, c)
        for m in messages:
            await h.send(tg_id, m)
        assert t("cancelled") in await h.send_text(tg_id, "/cancel"), (clicks, messages)


# ------------------------------------------------------------------ misc workers
async def test_daily_report_and_heartbeat(h, tmp_path):
    await seed(h)
    worker = DailyReportWorker(h.ctx)
    async with h.ctx.sessionmaker() as s:
        report = await worker.build_report(s)
    assert "Daily summary" in report and "Profit" in report
    async with h.ctx.sessionmaker() as s:
        await SettingsService(s, h.ctx.config).set("daily_report_last", "2000-01-01")
        await s.commit()
    delay = await worker.tick()
    assert delay is not None and delay > 0
    now_local = utcnow().astimezone(h.ctx.config.tz)
    if now_local.hour >= 9:
        assert any(isinstance(r, SendMessage) and "Daily summary" in r.text for r in h.session.requests)
    h.ctx.config.__dict__["data_dir"] = str(tmp_path)
    await HeartbeatWorker(h.ctx).tick()
    assert (tmp_path / "heartbeat").exists()
    from datetime import datetime

    assert seconds_until(9, datetime(2026, 1, 1, 8, 0, tzinfo=h.ctx.config.tz)) == 3600
    assert seconds_until(9, datetime(2026, 1, 1, 10, 0, tzinfo=h.ctx.config.tz)) == 23 * 3600


async def test_invoice_status_texts_cover_all():
    from app.bot.views import INVOICE_STATUS_TEXT, ORDER_EMOJI

    assert set(INVOICE_STATUS_TEXT) == set(InvoiceStatus)
    assert set(ORDER_EMOJI) == set(OrderStatus)
    assert timedelta(seconds=1)


MENU_EXPECTATIONS = [
    ("btn_new_order", "Choose a platform"),
    ("btn_add_funds", "Choose a payment method"),
    ("btn_balance", "Your balance"),
    ("btn_orders", "Your orders"),
    ("btn_support", "Open tickets"),
    ("btn_profile", "Profile"),
    ("btn_help", "How it works"),
]
COMMAND_EXPECTATIONS = [
    ("/new", "Choose a platform"),
    ("/services", "Choose a platform"),
    ("/deposit", "Choose a payment method"),
    ("/balance", "Your balance"),
    ("/orders", "Your orders"),
    ("/order 1", "Order #1"),
    ("/support", "Open tickets"),
    ("/help", "How it works"),
    ("/menu", "Main menu"),
    ("/start", "Welcome"),
]


async def _flow_setups(h, ids):
    from app.bot.callbacks import CatCb, DepCb, SvcCb, TkCb

    return [
        [CatCb(a="s")],
        [SvcCb(a="o", id=ids["svc"])],
        [SvcCb(a="o", id=ids["svc"]), "https://x.com/q"],
        [SvcCb(a="o", id=ids["svc"]), "https://x.com/q", "1000"],
        [DepCb(a="own", net="trc20")],
        [TkCb(a="cat", cat="order")],
        [TkCb(a="cat", cat="payment"), TkCb(a="skip")],
        [TkCb(a="cat", cat="other")],
    ]


async def test_menu_buttons_and_commands_work_from_every_state(h):
    ids = await seed(h)
    setups = await _flow_setups(h, ids)
    checks = [(t(key), expected) for key, expected in MENU_EXPECTATIONS] + COMMAND_EXPECTATIONS
    for steps in setups:
        for trigger, expected in checks:
            for step in steps:
                if isinstance(step, str):
                    await h.send(USER_TG, step)
                else:
                    await h.click(USER_TG, step)
            text = await h.send_text(USER_TG, trigger)
            assert expected in text, (steps, trigger, text[:120])


async def test_staff_commands_work_from_customer_and_admin_states(h):
    ids = await seed(h)
    from app.bot.callbacks import CatCb

    await h.click(OWNER_TG, CatCb(a="s"))
    assert "Admin panel" in await h.send_text(OWNER_TG, "/admin")
    await h.click(OWNER_TG, AdmCb(s="pr", a="gm"))
    assert "Support queues" in await h.send_text(OWNER_TG, "/tickets")
    await h.click(OWNER_TG, AdmCb(s="pr", a="gm"))
    assert t("adm_ledger_ok") in await h.send_text(OWNER_TG, "/audit")
    await h.click(OWNER_TG, AdmCb(s="us", a="find"))
    assert "Choose a platform" in await h.send_text(OWNER_TG, t("btn_new_order"))
    assert ids
