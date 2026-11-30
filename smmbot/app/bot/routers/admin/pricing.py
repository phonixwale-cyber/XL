"""💹 Pricing: global/category margins, floors, cost-vs-price preview, FX mode/rate, reset overrides."""

from __future__ import annotations

from decimal import Decimal

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import AdmCb
from app.bot.routers.admin.common import (
    ADMIN,
    InputContext,
    admin_input,
    ask_input,
    back_kb,
    parse_decimal,
    parse_int,
)
from app.bot.texts import t
from app.bot.utils import answer_cb, btn, edit_or_send, kb, kb_rows, nav_row, paginate
from app.bot.views import money
from app.context import AppContext
from app.db.models import Category, ShopService, User
from app.services.audit import AuditService
from app.services.catalog import CatalogService
from app.services.fx import FxUnavailableError
from app.services.pricing import PricingService
from app.services.settings import SettingsService
from app.utils.timeutil import fmt_age, utcnow

router = Router(name="admin_pricing")
BACK = AdmCb(s="pr")


async def pricing_view(ctx: AppContext, session: AsyncSession) -> tuple[str, InlineKeyboardMarkup]:
    st = SettingsService(session, ctx.config)
    snap = await st.fx_snapshot()
    mode = await st.fx_mode()
    manual = await st.fx_manual_rate()
    auto_line = (
        t("adm_fx_auto_line", rate=str(snap.usd_inr), source=snap.source, age=fmt_age(utcnow() - snap.updated_at))
        if snap
        else t("adm_fx_none_line")
    )
    text = t(
        "adm_pricing",
        margin=str(await st.margin_percent()),
        min_price=money(ctx.config, await st.min_price_per_1000()),
        min_charge=money(ctx.config, await st.min_order_charge()),
        currency=ctx.config.shop_currency,
        mode=mode,
        auto=auto_line,
        manual=str(manual) if manual else "—",
    )
    markup = kb(
        [(t("adm_btn_global_margin"), AdmCb(s="pr", a="gm"))],
        [(t("adm_btn_min_price"), AdmCb(s="pr", a="mp")), (t("adm_btn_min_charge"), AdmCb(s="pr", a="mc"))],
        [(t("adm_btn_cat_margins"), AdmCb(s="pr", a="cats")), (t("adm_btn_preview"), AdmCb(s="pr", a="pv"))],
        [
            (t("adm_btn_fx_toggle", mode="manual" if mode == "auto" else "auto"), AdmCb(s="pr", a="fxm")),
            (t("adm_btn_fx_manual"), AdmCb(s="pr", a="fxr")),
        ],
        [(t("adm_btn_fx_update"), AdmCb(s="pr", a="fxu")), (t("adm_btn_reset_overrides"), AdmCb(s="pr", a="rst"))],
        [(t("btn_back"), AdmCb(s="m"))],
    )
    return text, markup


@router.callback_query(AdmCb.filter((F.s == "pr") & (F.a == "")), flags=ADMIN)
async def cb_pricing(cb: CallbackQuery, state: FSMContext, ctx: AppContext, session: AsyncSession) -> None:
    await state.clear()
    await answer_cb(cb)
    text, markup = await pricing_view(ctx, session)
    await edit_or_send(cb, text, markup)


PROMPTS = {
    "gm": ("margin_global", "adm_ask_global_margin"),
    "mp": ("min_price", "adm_ask_min_price"),
    "mc": ("min_charge", "adm_ask_min_charge"),
    "fxr": ("fx_manual", "adm_ask_fx_manual"),
    "pv": ("preview", "adm_ask_preview"),
}


@router.callback_query(AdmCb.filter((F.s == "pr") & F.a.in_(set(PROMPTS))), flags=ADMIN)
async def cb_pricing_prompt(cb: CallbackQuery, callback_data: AdmCb, state: FSMContext, ctx: AppContext) -> None:
    kind, key = PROMPTS[callback_data.a]
    await ask_input(cb, state, kind, t(key, currency=ctx.config.shop_currency), BACK)


async def _save_setting(ic: InputContext, key: str, value: Decimal, action: str) -> None:
    st = SettingsService(ic.session, ic.ctx.config)
    before = await st.get(key)
    await st.set_decimal(key, value)
    await AuditService(ic.session).log(ic.user.id, action, key, before=before, after=str(value))
    await ic.session.commit()
    text, markup = await pricing_view(ic.ctx, ic.session)
    await ic.say(t("adm_saved") + "\n\n" + text, markup)


@admin_input("margin_global")
async def input_global_margin(ic: InputContext) -> bool:
    value = parse_decimal(ic.text, minimum=Decimal(0), maximum=Decimal(10000))
    if value is None:
        return await ic.invalid(t("adm_hint_percent"))
    await _save_setting(ic, "margin_percent", value, "margin_global")
    return True


@admin_input("min_price")
async def input_min_price(ic: InputContext) -> bool:
    value = parse_decimal(ic.text, minimum=Decimal(0), maximum=Decimal(100000))
    if value is None:
        return await ic.invalid(t("adm_hint_amount"))
    await _save_setting(ic, "min_price_per_1000", value, "min_price_per_1000")
    return True


@admin_input("min_charge")
async def input_min_charge(ic: InputContext) -> bool:
    value = parse_decimal(ic.text, minimum=Decimal(0), maximum=Decimal(100000))
    if value is None:
        return await ic.invalid(t("adm_hint_amount"))
    await _save_setting(ic, "min_order_charge", value, "min_order_charge")
    return True


@admin_input("fx_manual")
async def input_fx_manual(ic: InputContext) -> bool:
    value = parse_decimal(ic.text, minimum=Decimal(30), maximum=Decimal(300))
    if value is None:
        return await ic.invalid(t("adm_hint_fx"))
    st = SettingsService(ic.session, ic.ctx.config)
    await st.set("fx_mode", "manual")
    await _save_setting(ic, "fx_manual_usd_inr", value, "fx_manual_rate")
    return True


@admin_input("preview")
async def input_preview(ic: InputContext) -> bool:
    sid = parse_int(ic.text, minimum=1)
    svc = await CatalogService(ic.session).get(sid) if sid else None
    if svc is None:
        return await ic.invalid(t("adm_hint_service_id"))
    await ic.say(await preview_text(ic.ctx, ic.session, svc), back_kb(BACK))
    return True


async def preview_text(ctx: AppContext, session: AsyncSession, svc: ShopService) -> str:
    pricing = PricingService(session, ctx.config, ctx.fx)
    try:
        quote = await pricing.quote(svc, 1000, check_loss=False)
    except FxUnavailableError:
        return t("adm_preview_no_fx")
    margin_source = (
        "service"
        if svc.margin_percent is not None
        else ("category" if svc.category.margin_percent is not None else "global")
    )
    return t(
        "adm_preview",
        id=svc.id,
        name=svc.display_name,
        provider_id=svc.provider_service.provider_id,
        rate=str(svc.provider_service.rate),
        fx=str(quote.fx_rate.quantize(Decimal("0.00000001"))),
        cost=money(ctx.config, quote.cost),
        margin=str(quote.margin),
        source=margin_source,
        price=money(ctx.config, quote.price_per_1000),
        profit=money(ctx.config, quote.charge - quote.cost),
        warning=t("adm_preview_loss") if quote.charge <= quote.cost else "",
    )


@router.callback_query(AdmCb.filter((F.s == "pr") & (F.a == "cats")), flags=ADMIN)
async def cb_category_margins(cb: CallbackQuery, callback_data: AdmCb, session: AsyncSession) -> None:
    from sqlalchemy import select

    cats = list(
        (await session.execute(select(Category).order_by(Category.platform, Category.display_name))).scalars().all()
    )
    items, page, pages = paginate(cats, callback_data.page)
    await answer_cb(cb)
    rows = [
        [
            btn(
                f"{c.platform} · {c.display_name} — {c.margin_percent if c.margin_percent is not None else '·'}%",
                AdmCb(s="pr", a="cat", id=c.id),
            )
        ]
        for c in items
    ]
    rows.append(nav_row(page, pages, lambda p: AdmCb(s="pr", a="cats", page=p)))
    rows.append([btn(t("btn_back"), BACK)])
    await edit_or_send(cb, t("adm_cat_margins"), kb_rows(rows))


@router.callback_query(AdmCb.filter((F.s == "pr") & (F.a == "cat")), flags=ADMIN)
async def cb_category_margin(cb: CallbackQuery, callback_data: AdmCb, state: FSMContext, session: AsyncSession) -> None:
    cat = await session.get(Category, callback_data.id)
    if cat is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    current = f"{cat.margin_percent}%" if cat.margin_percent is not None else t("adm_inherit")
    await ask_input(
        cb,
        state,
        "margin_cat",
        t("adm_ask_cat_margin", name=f"{cat.platform} · {cat.display_name}", current=current),
        AdmCb(s="pr", a="cats"),
        target=cat.id,
    )


def parse_margin_or_clear(text: str) -> tuple[bool, Decimal | None]:
    """Returns (valid, value); value None means 'clear override'."""
    if text.strip().lower() in {"-", "clear", "reset", "none", "inherit"}:
        return True, None
    value = parse_decimal(text, minimum=Decimal(0), maximum=Decimal(10000))
    return value is not None, value


@admin_input("margin_cat")
async def input_category_margin(ic: InputContext) -> bool:
    cat = await ic.session.get(Category, int(ic.data.get("target", 0)))
    if cat is None:
        await ic.say(t("not_found"))
        return True
    valid, value = parse_margin_or_clear(ic.text)
    if not valid:
        return await ic.invalid(t("adm_hint_percent_or_clear"))
    before = str(cat.margin_percent) if cat.margin_percent is not None else None
    cat.margin_percent = value
    await AuditService(ic.session).log(
        ic.user.id,
        "margin_category",
        f"category:{cat.id}",
        before=before,
        after=str(value) if value is not None else None,
    )
    await ic.session.commit()
    await ic.say(t("adm_saved"), back_kb(AdmCb(s="pr", a="cats")))
    return True


@router.callback_query(AdmCb.filter((F.s == "pr") & (F.a == "fxm")), flags=ADMIN)
async def cb_fx_mode(cb: CallbackQuery, ctx: AppContext, session: AsyncSession, user: User) -> None:
    st = SettingsService(session, ctx.config)
    mode = await st.fx_mode()
    new = "manual" if mode == "auto" else "auto"
    if new == "manual" and not await st.fx_manual_rate():
        await answer_cb(cb, t("adm_fx_set_manual_first"), alert=True)
        return
    await st.set("fx_mode", new)
    await AuditService(session).log(user.id, "fx_mode", "fx_mode", before=mode, after=new)
    await session.commit()
    await answer_cb(cb, t("adm_saved"))
    text, markup = await pricing_view(ctx, session)
    await edit_or_send(cb, text, markup)


@router.callback_query(AdmCb.filter((F.s == "pr") & (F.a == "fxu")), flags=ADMIN)
async def cb_fx_update(cb: CallbackQuery, ctx: AppContext, session: AsyncSession) -> None:
    try:
        snap = await ctx.fx.update(session)
        await session.commit()
        await answer_cb(cb, t("adm_fx_updated", rate=str(snap.usd_inr), source=snap.source)[:190], alert=True)
    except FxUnavailableError as exc:
        await session.rollback()
        await answer_cb(cb, t("adm_fx_update_failed", error=str(exc))[:190], alert=True)
    text, markup = await pricing_view(ctx, session)
    await edit_or_send(cb, text, markup)


@router.callback_query(AdmCb.filter((F.s == "pr") & (F.a == "rst")), flags=ADMIN)
async def cb_reset_confirm(cb: CallbackQuery) -> None:
    await answer_cb(cb)
    await edit_or_send(
        cb,
        t("adm_reset_overrides_q"),
        kb([(t("adm_yes"), AdmCb(s="pr", a="rsty")), (t("adm_no"), BACK)]),
    )


@router.callback_query(AdmCb.filter((F.s == "pr") & (F.a == "rsty")), flags=ADMIN)
async def cb_reset(cb: CallbackQuery, ctx: AppContext, session: AsyncSession, user: User) -> None:
    await session.execute(update(ShopService).values(margin_percent=None))
    await session.execute(update(Category).values(margin_percent=None))
    await AuditService(session).log(user.id, "margin_reset_all", "all")
    await session.commit()
    await answer_cb(cb, t("adm_overrides_reset"))
    text, markup = await pricing_view(ctx, session)
    await edit_or_send(cb, text, markup)
