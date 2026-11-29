"""🧩 Services: sync, browse/search, enable/disable, rename, descriptions, limits, margins, platform mapping."""

from __future__ import annotations

import logging
from decimal import Decimal

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import AdmCb
from app.bot.routers.admin.common import ADMIN, InputContext, admin_input, ask_input, back_kb, parse_int
from app.bot.routers.admin.pricing import parse_margin_or_clear, preview_text
from app.bot.texts import t
from app.bot.utils import answer_cb, btn, edit_or_send, kb, kb_rows, nav_row, paginate
from app.context import AppContext
from app.db.enums import DisabledReason
from app.db.models import Category, ShopService, User
from app.provider.client import ProviderError
from app.services.audit import AuditService
from app.services.catalog import CatalogService, is_supported_type, platform_key
from app.utils.text import truncate
from app.utils.timeutil import fmt_dt, utcnow
from app.workers.service_sync import MANUAL_COOLDOWN, last_sync_time, run_service_sync

log = logging.getLogger(__name__)
router = Router(name="admin_services")
BACK = AdmCb(s="sv")


async def services_home(ctx: AppContext, session: AsyncSession) -> tuple[str, InlineKeyboardMarkup]:
    counts = await CatalogService(session).counts()
    last = await last_sync_time(ctx)
    text = t(
        "adm_services",
        total=counts["total"],
        visible=counts["visible"],
        unavailable=counts["unavailable"],
        last_sync=fmt_dt(last, ctx.config.tz) if last else "never",
    )
    markup = kb(
        [(t("adm_btn_sync"), AdmCb(s="sv", a="sync"))],
        [(t("adm_btn_browse"), AdmCb(s="sv", a="plats")), (t("adm_btn_search_svc"), AdmCb(s="sv", a="find"))],
        [(t("adm_btn_price_changes"), AdmCb(s="sv", a="chg"))],
        [(t("btn_back"), AdmCb(s="m"))],
    )
    return text, markup


@router.callback_query(AdmCb.filter((F.s == "sv") & (F.a == "")), flags=ADMIN)
async def cb_services(cb: CallbackQuery, state: FSMContext, ctx: AppContext, session: AsyncSession) -> None:
    await state.clear()
    await answer_cb(cb)
    text, markup = await services_home(ctx, session)
    await edit_or_send(cb, text, markup)


@router.callback_query(AdmCb.filter((F.s == "sv") & (F.a == "sync")), flags=ADMIN)
async def cb_sync(cb: CallbackQuery, ctx: AppContext, session: AsyncSession, user: User) -> None:
    last = await last_sync_time(ctx)
    if last is not None and utcnow() - last < MANUAL_COOLDOWN:
        await answer_cb(cb, t("adm_sync_cooldown"), alert=True)
        return
    if not ctx.provider.configured:
        await answer_cb(cb, t("adm_provider_not_configured"), alert=True)
        return
    await answer_cb(cb, t("adm_sync_started"))
    try:
        result = await run_service_sync(ctx)
    except ProviderError as exc:
        await edit_or_send(cb, t("adm_sync_failed", error=str(exc)), back_kb(BACK))
        return
    await AuditService(session).log(
        user.id,
        "service_sync",
        "manual",
        after={"total": result.total, "new": result.created, "removed": result.removed},
    )
    await session.commit()
    text = t(
        "adm_sync_done",
        total=result.total,
        created=result.created,
        removed=result.removed,
        restored=result.restored,
        changes=len(result.price_changes),
        unsupported=result.unsupported,
    )
    await edit_or_send(cb, text, back_kb(BACK))


@router.callback_query(AdmCb.filter((F.s == "sv") & (F.a == "plats")), flags=ADMIN)
async def cb_platforms(cb: CallbackQuery, callback_data: AdmCb, session: AsyncSession) -> None:
    platforms = await CatalogService(session).all_platforms()
    items, page, pages = paginate(platforms, callback_data.page)
    await answer_cb(cb)
    rows = [[btn(p, AdmCb(s="sv", a="cats", v=platform_key(p)))] for p in items]
    rows.append(nav_row(page, pages, lambda p: AdmCb(s="sv", a="plats", page=p)))
    rows.append([btn(t("btn_back"), BACK)])
    await edit_or_send(cb, t("adm_platforms") if platforms else t("adm_no_services"), kb_rows(rows))


@router.callback_query(AdmCb.filter((F.s == "sv") & (F.a == "cats")), flags=ADMIN)
async def cb_categories(cb: CallbackQuery, callback_data: AdmCb, session: AsyncSession) -> None:
    catalog = CatalogService(session)
    platform = await catalog.resolve_platform(callback_data.v, include_hidden=True)
    if platform is None:
        await answer_cb(cb, t("expired_button"))
        return
    cats = await catalog.all_categories(platform)
    items, page, pages = paginate(cats, callback_data.page)
    await answer_cb(cb)
    rows = [
        [btn(f"{'✅' if c.enabled else '🚫'} {truncate(c.display_name, 40)}", AdmCb(s="sv", a="cat", id=c.id))]
        for c in items
    ]
    rows.append(nav_row(page, pages, lambda p: AdmCb(s="sv", a="cats", v=callback_data.v, page=p)))
    rows.append([btn(t("btn_back"), AdmCb(s="sv", a="plats"))])
    await edit_or_send(cb, t("adm_categories", platform=platform), kb_rows(rows))


async def category_card(session: AsyncSession, cat: Category) -> tuple[str, InlineKeyboardMarkup]:
    count = len(await CatalogService(session).all_services_in_category(cat.id))
    text = t(
        "adm_category_card",
        id=cat.id,
        platform=cat.platform,
        name=cat.name,
        display=cat.display_name,
        enabled="✅" if cat.enabled else "🚫",
        margin=f"{cat.margin_percent}%" if cat.margin_percent is not None else t("adm_inherit"),
        count=count,
    )
    markup = kb(
        [
            (t("adm_btn_toggle"), AdmCb(s="sv", a="catt", id=cat.id)),
            (t("adm_btn_services_list"), AdmCb(s="sv", a="list", id=cat.id)),
        ],
        [
            (t("adm_btn_rename"), AdmCb(s="sv", a="catn", id=cat.id)),
            (t("adm_btn_margin"), AdmCb(s="sv", a="catm", id=cat.id)),
        ],
        [(t("adm_btn_platform"), AdmCb(s="sv", a="catp", id=cat.id))],
        [(t("btn_back"), AdmCb(s="sv", a="cats", v=platform_key(cat.platform)))],
    )
    return text, markup


@router.callback_query(AdmCb.filter((F.s == "sv") & (F.a == "cat")), flags=ADMIN)
async def cb_category(cb: CallbackQuery, callback_data: AdmCb, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    cat = await session.get(Category, callback_data.id)
    if cat is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    await answer_cb(cb)
    text, markup = await category_card(session, cat)
    await edit_or_send(cb, text, markup)


@router.callback_query(AdmCb.filter((F.s == "sv") & (F.a == "catt")), flags=ADMIN)
async def cb_category_toggle(cb: CallbackQuery, callback_data: AdmCb, session: AsyncSession, user: User) -> None:
    cat = await session.get(Category, callback_data.id)
    if cat is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    cat.enabled = not cat.enabled
    await AuditService(session).log(user.id, "category_toggle", f"category:{cat.id}", after={"enabled": cat.enabled})
    await session.commit()
    await answer_cb(cb, t("adm_saved"))
    text, markup = await category_card(session, cat)
    await edit_or_send(cb, text, markup)


CAT_PROMPTS = {
    "catn": ("cat_rename", "adm_ask_cat_rename"),
    "catm": ("margin_cat_sv", "adm_ask_margin"),
    "catp": ("cat_platform", "adm_ask_platform"),
}


@router.callback_query(AdmCb.filter((F.s == "sv") & F.a.in_(set(CAT_PROMPTS))), flags=ADMIN)
async def cb_category_prompt(cb: CallbackQuery, callback_data: AdmCb, state: FSMContext) -> None:
    kind, key = CAT_PROMPTS[callback_data.a]
    await ask_input(cb, state, kind, t(key), AdmCb(s="sv", a="cat", id=callback_data.id), target=callback_data.id)


@admin_input("cat_rename")
async def input_cat_rename(ic: InputContext) -> bool:
    cat = await ic.session.get(Category, int(ic.data.get("target", 0)))
    if cat is None:
        return True
    if not ic.text or len(ic.text) > 200:
        return await ic.invalid(t("adm_hint_name"))
    before = cat.display_name
    cat.display_name = ic.text
    await AuditService(ic.session).log(
        ic.user.id, "category_rename", f"category:{cat.id}", before=before, after=ic.text
    )
    await ic.session.commit()
    text, markup = await category_card(ic.session, cat)
    await ic.say(t("adm_saved") + "\n\n" + text, markup)
    return True


@admin_input("margin_cat_sv")
async def input_cat_margin_sv(ic: InputContext) -> bool:
    cat = await ic.session.get(Category, int(ic.data.get("target", 0)))
    if cat is None:
        return True
    valid, value = parse_margin_or_clear(ic.text)
    if not valid:
        return await ic.invalid(t("adm_hint_percent_or_clear"))
    cat.margin_percent = value
    await AuditService(ic.session).log(ic.user.id, "margin_category", f"category:{cat.id}", after=str(value))
    await ic.session.commit()
    text, markup = await category_card(ic.session, cat)
    await ic.say(t("adm_saved") + "\n\n" + text, markup)
    return True


@admin_input("cat_platform")
async def input_cat_platform(ic: InputContext) -> bool:
    cat = await ic.session.get(Category, int(ic.data.get("target", 0)))
    if cat is None:
        return True
    name = ic.text
    if not name or len(name) > 32 or ":" in name:
        return await ic.invalid(t("adm_hint_platform"))
    from sqlalchemy import select

    clash = (
        await ic.session.execute(select(Category).where(Category.platform == name, Category.name == cat.name))
    ).scalar_one_or_none()
    if clash is not None and clash.id != cat.id:
        return await ic.invalid(t("adm_hint_platform_clash"))
    before = cat.platform
    cat.platform = name
    await AuditService(ic.session).log(ic.user.id, "category_platform", f"category:{cat.id}", before=before, after=name)
    await ic.session.commit()
    text, markup = await category_card(ic.session, cat)
    await ic.say(t("adm_saved") + "\n\n" + text, markup)
    return True


@router.callback_query(AdmCb.filter((F.s == "sv") & (F.a == "list")), flags=ADMIN)
async def cb_service_list(cb: CallbackQuery, callback_data: AdmCb, session: AsyncSession) -> None:
    services = await CatalogService(session).all_services_in_category(callback_data.id)
    items, page, pages = paginate(services, callback_data.page)
    await answer_cb(cb)
    rows = [
        [btn(f"{'✅' if s.visible else '🚫'} #{s.id} {truncate(s.display_name, 36)}", AdmCb(s="sv", a="svc", id=s.id))]
        for s in items
    ]
    rows.append(nav_row(page, pages, lambda p: AdmCb(s="sv", a="list", id=callback_data.id, page=p)))
    rows.append([btn(t("btn_back"), AdmCb(s="sv", a="cat", id=callback_data.id))])
    await edit_or_send(cb, t("adm_service_list"), kb_rows(rows))


async def service_card(ctx: AppContext, session: AsyncSession, svc: ShopService) -> tuple[str, InlineKeyboardMarkup]:
    prov = svc.provider_service
    text = t(
        "adm_service_card",
        id=svc.id,
        name=svc.display_name,
        provider_id=prov.provider_id,
        provider_name=prov.name,
        type=prov.type or "—",
        category=f"{svc.category.platform} · {svc.category.display_name}",
        rate=str(prov.rate),
        min=prov.min_qty,
        max=prov.max_qty,
        custom_min=svc.custom_min if svc.custom_min is not None else "—",
        custom_max=svc.custom_max if svc.custom_max is not None else "—",
        margin=f"{svc.margin_percent}%" if svc.margin_percent is not None else t("adm_inherit"),
        enabled="✅" if svc.enabled else "🚫",
        reason=svc.disabled_reason.value if svc.disabled_reason else "—",
        available="✅" if prov.is_available else "❌",
        refill=str(prov.refill) if prov.refill is not None else "?",
        cancel=str(prov.cancel) if prov.cancel is not None else "?",
        description=truncate(svc.description or "—", 600),
    )
    text += "\n\n" + await preview_text(ctx, session, svc)
    markup = kb(
        [
            (t("adm_btn_toggle"), AdmCb(s="sv", a="tog", id=svc.id)),
            (t("adm_btn_rename"), AdmCb(s="sv", a="ren", id=svc.id)),
        ],
        [
            (t("adm_btn_description"), AdmCb(s="sv", a="desc", id=svc.id)),
            (t("adm_btn_margin"), AdmCb(s="sv", a="mrg", id=svc.id)),
        ],
        [(t("adm_btn_min"), AdmCb(s="sv", a="min", id=svc.id)), (t("adm_btn_max"), AdmCb(s="sv", a="max", id=svc.id))],
        [(t("adm_btn_move"), AdmCb(s="sv", a="move", id=svc.id))],
        [(t("btn_back"), AdmCb(s="sv", a="list", id=svc.category_id))],
    )
    return text, markup


@router.callback_query(AdmCb.filter((F.s == "sv") & (F.a == "svc")), flags=ADMIN)
async def cb_service(
    cb: CallbackQuery, callback_data: AdmCb, state: FSMContext, ctx: AppContext, session: AsyncSession
) -> None:
    await state.clear()
    svc = await session.get(ShopService, callback_data.id)
    if svc is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    await answer_cb(cb)
    text, markup = await service_card(ctx, session, svc)
    await edit_or_send(cb, text, markup)


@router.callback_query(AdmCb.filter((F.s == "sv") & (F.a == "tog")), flags=ADMIN)
async def cb_service_toggle(
    cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    svc = await session.get(ShopService, callback_data.id)
    if svc is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    if not svc.enabled:
        if not is_supported_type(svc.provider_service.type):
            await answer_cb(cb, t("adm_unsupported_type"), alert=True)
            return
        if not svc.provider_service.is_available:
            await answer_cb(cb, t("adm_provider_removed"), alert=True)
            return
        svc.enabled = True
        svc.disabled_reason = None
    else:
        svc.enabled = False
        svc.disabled_reason = DisabledReason.MANUAL
    await AuditService(session).log(user.id, "service_toggle", f"service:{svc.id}", after={"enabled": svc.enabled})
    await session.commit()
    await answer_cb(cb, t("adm_saved"))
    text, markup = await service_card(ctx, session, svc)
    await edit_or_send(cb, text, markup)


SVC_PROMPTS = {
    "ren": ("svc_rename", "adm_ask_rename"),
    "desc": ("svc_desc", "adm_ask_description"),
    "mrg": ("margin_svc", "adm_ask_margin"),
    "min": ("svc_min", "adm_ask_min"),
    "max": ("svc_max", "adm_ask_max"),
    "move": ("svc_move", "adm_ask_move"),
}


@router.callback_query(AdmCb.filter((F.s == "sv") & F.a.in_(set(SVC_PROMPTS))), flags=ADMIN)
async def cb_service_prompt(cb: CallbackQuery, callback_data: AdmCb, state: FSMContext, session: AsyncSession) -> None:
    svc = await session.get(ShopService, callback_data.id)
    if svc is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    kind, key = SVC_PROMPTS[callback_data.a]
    prompt = t(key, min=svc.provider_service.min_qty, max=svc.provider_service.max_qty)
    await ask_input(cb, state, kind, prompt, AdmCb(s="sv", a="svc", id=svc.id), target=svc.id)


async def _svc_saved(ic: InputContext, svc: ShopService, action: str, before: object, after: object) -> bool:
    await AuditService(ic.session).log(ic.user.id, action, f"service:{svc.id}", before=before, after=after)
    await ic.session.commit()
    await ic.session.refresh(svc)
    text, markup = await service_card(ic.ctx, ic.session, svc)
    await ic.say(t("adm_saved") + "\n\n" + text, markup)
    return True


async def _target_service(ic: InputContext) -> ShopService | None:
    return await ic.session.get(ShopService, int(ic.data.get("target", 0)))


@admin_input("svc_rename")
async def input_svc_rename(ic: InputContext) -> bool:
    svc = await _target_service(ic)
    if svc is None:
        return True
    if not ic.text or len(ic.text) > 256:
        return await ic.invalid(t("adm_hint_name"))
    before, svc.display_name = svc.display_name, ic.text
    return await _svc_saved(ic, svc, "service_rename", before, ic.text)


@admin_input("svc_desc")
async def input_svc_desc(ic: InputContext) -> bool:
    svc = await _target_service(ic)
    if svc is None:
        return True
    if len(ic.text) > 2000:
        return await ic.invalid(t("adm_hint_description"))
    value = None if ic.text.lower() in {"-", "clear"} else ic.text
    before, svc.description = svc.description, value
    return await _svc_saved(ic, svc, "service_description", before, value)


@admin_input("margin_svc")
async def input_svc_margin(ic: InputContext) -> bool:
    svc = await _target_service(ic)
    if svc is None:
        return True
    valid, value = parse_margin_or_clear(ic.text)
    if not valid:
        return await ic.invalid(t("adm_hint_percent_or_clear"))
    before, svc.margin_percent = svc.margin_percent, value
    return await _svc_saved(ic, svc, "margin_service", str(before), str(value))


async def _svc_limit(ic: InputContext, field: str) -> bool:
    svc = await _target_service(ic)
    if svc is None:
        return True
    prov = svc.provider_service
    if ic.text.lower() in {"-", "clear"}:
        value: int | None = None
    else:
        value = parse_int(ic.text, minimum=prov.min_qty, maximum=prov.max_qty)
        if value is None:
            return await ic.invalid(t("adm_hint_range", min=prov.min_qty, max=prov.max_qty))
    other_min = value if field == "custom_min" else svc.custom_min
    other_max = value if field == "custom_max" else svc.custom_max
    if other_min is not None and other_max is not None and other_min > other_max:
        return await ic.invalid(t("adm_hint_min_le_max"))
    before = getattr(svc, field)
    setattr(svc, field, value)
    return await _svc_saved(ic, svc, f"service_{field}", before, value)


@admin_input("svc_min")
async def input_svc_min(ic: InputContext) -> bool:
    return await _svc_limit(ic, "custom_min")


@admin_input("svc_max")
async def input_svc_max(ic: InputContext) -> bool:
    return await _svc_limit(ic, "custom_max")


@admin_input("svc_move")
async def input_svc_move(ic: InputContext) -> bool:
    svc = await _target_service(ic)
    if svc is None:
        return True
    platform, sep, category = ic.text.partition("/")
    platform, category = platform.strip(), category.strip()
    if not sep or not platform or not category or len(platform) > 32 or ":" in platform or len(category) > 200:
        return await ic.invalid(t("adm_hint_move"))
    before = f"{svc.category.platform} / {svc.category.name}"
    await CatalogService(ic.session).move_service(svc, platform, category)
    return await _svc_saved(ic, svc, "service_move", before, f"{platform} / {category}")


@router.callback_query(AdmCb.filter((F.s == "sv") & (F.a == "find")), flags=ADMIN)
async def cb_find(cb: CallbackQuery, state: FSMContext) -> None:
    await ask_input(cb, state, "svc_find", t("adm_ask_svc_search"), BACK)


@admin_input("svc_find")
async def input_svc_find(ic: InputContext) -> bool:
    if not ic.text or len(ic.text) > 100:
        return await ic.invalid(t("adm_hint_search"))
    results = await CatalogService(ic.session).search(ic.text, include_hidden=True, limit=24)
    if not results:
        await ic.say(t("adm_nothing_found"), back_kb(BACK))
        return True
    rows = [
        [btn(f"{'✅' if s.visible else '🚫'} #{s.id} {truncate(s.display_name, 36)}", AdmCb(s="sv", a="svc", id=s.id))]
        for s in results
    ]
    rows.append([btn(t("btn_back"), BACK)])
    await ic.say(t("adm_search_results"), kb_rows(rows))
    return True


@router.callback_query(AdmCb.filter((F.s == "sv") & (F.a == "chg")), flags=ADMIN)
async def cb_price_changes(cb: CallbackQuery, ctx: AppContext, session: AsyncSession) -> None:
    await answer_cb(cb)
    changes = await CatalogService(session).recent_price_changes(25)
    if not changes:
        await edit_or_send(cb, t("adm_no_price_changes"), back_kb(BACK))
        return
    lines = [t("adm_price_changes_title")]
    for p in changes:
        arrow = "🔺" if p.previous_rate is not None and p.rate > p.previous_rate else "🔻"
        lines.append(
            t(
                "adm_price_change_line",
                arrow=arrow,
                provider_id=p.provider_id,
                name=truncate(p.name, 40),
                old=str(p.previous_rate or Decimal(0)),
                new=str(p.rate),
                date=fmt_dt(p.rate_changed_at, ctx.config.tz),
            )
        )
    await edit_or_send(cb, "\n".join(lines), back_kb(BACK))
