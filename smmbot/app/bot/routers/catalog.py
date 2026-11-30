"""Catalog: Platform → Category → Service (8 per page), search, service card."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import CatCb, MenuCb, SvcCb

# Commands and menu buttons register on the first router so they work from ANY FSM state.
from app.bot.routers.common import router as entry_router
from app.bot.states import OrderFlow, SearchFlow
from app.bot.texts import Html, all_labels, t
from app.bot.utils import answer_cb, btn, edit_or_send, kb, kb_rows, nav_row, paginate, reply
from app.bot.views import money
from app.context import AppContext
from app.db.models import ShopService
from app.services.catalog import CatalogService, platform_key
from app.services.fx import FxUnavailableError
from app.services.pricing import PricingService
from app.utils.text import truncate

router = Router(name="catalog")


async def _price_text(ctx: AppContext, session: AsyncSession, svc: ShopService) -> str:
    try:
        return money(ctx.config, await PricingService(session, ctx.config, ctx.fx).price_per_1000(svc))
    except FxUnavailableError:
        return "—"


async def platforms_view(ctx: AppContext, session: AsyncSession, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    platforms = await CatalogService(session).platforms()
    if not platforms:
        return t("catalog_empty"), kb([(t("btn_home"), MenuCb(a="home"))])
    items, page, pages = paginate(platforms, page)
    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(items), 2):
        rows.append([btn(p, CatCb(a="c", plat=platform_key(p))) for p in items[i : i + 2]])
    rows.append(nav_row(page, pages, lambda p: CatCb(a="p", page=p)))
    rows.append([btn(t("btn_search"), CatCb(a="s"))])
    return t("catalog_platforms"), kb_rows(rows)


async def categories_view(
    ctx: AppContext, session: AsyncSession, plat_key: str, page: int = 0
) -> tuple[str, InlineKeyboardMarkup] | None:
    catalog = CatalogService(session)
    platform = await catalog.resolve_platform(plat_key)
    if platform is None:
        return None
    cats = await catalog.categories(platform)
    items, page, pages = paginate(cats, page)
    rows = [[btn(c.display_name, CatCb(a="l", cat=c.id))] for c in items]
    rows.append(nav_row(page, pages, lambda p: CatCb(a="c", plat=plat_key, page=p)))
    rows.append([btn(t("btn_back"), CatCb(a="p"))])
    return t("catalog_categories", platform=platform), kb_rows(rows)


async def services_view(
    ctx: AppContext, session: AsyncSession, category_id: int, page: int = 0
) -> tuple[str, InlineKeyboardMarkup] | None:
    catalog = CatalogService(session)
    services = await catalog.services_in_category(category_id)
    if not services:
        return None
    category = services[0].category
    items, page, pages = paginate(services, page)
    pricing = PricingService(session, ctx.config, ctx.fx)
    rows = []
    for svc in items:
        try:
            price = money(ctx.config, await pricing.price_per_1000(svc))
        except FxUnavailableError:
            price = "—"
        label = t("catalog_service_line", id=svc.id, name=truncate(svc.display_name, 40), price=price)
        rows.append([btn(label, SvcCb(a="v", id=svc.id, page=page))])
    rows.append(nav_row(page, pages, lambda p: CatCb(a="l", cat=category_id, page=p)))
    rows.append([btn(t("btn_back"), CatCb(a="c", plat=platform_key(category.platform)))])
    return t("catalog_services", category=category.display_name), kb_rows(rows)


async def service_card(
    ctx: AppContext, session: AsyncSession, svc: ShopService, page: int = 0
) -> tuple[str, InlineKeyboardMarkup]:
    prov = svc.provider_service
    extras = ""
    if prov.refill is not None:
        extras += t("service_refill_yes" if prov.refill else "service_refill_no")
    if prov.cancel is not None:
        extras += t("service_cancel_yes" if prov.cancel else "service_cancel_no")
    description = t("service_description", description=truncate(svc.description, 1500)) if svc.description else ""
    text = t(
        "service_card",
        name=svc.display_name,
        id=svc.id,
        price=await _price_text(ctx, session, svc),
        min=svc.min_qty,
        max=svc.max_qty,
        extras=Html(extras),
        description=Html(description),
    )
    markup = kb(
        [(t("btn_order_this"), SvcCb(a="o", id=svc.id))],
        [(t("btn_back"), CatCb(a="l", cat=svc.category_id, page=page))],
    )
    return text, markup


@entry_router.message(Command("new", "services"))
@entry_router.message(F.text.in_(all_labels("btn_new_order")))
async def cmd_catalog(message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession) -> None:
    await state.clear()
    text, markup = await platforms_view(ctx, session)
    await reply(message, text, markup)


@router.callback_query(MenuCb.filter(F.a == "catalog"))
async def cb_catalog(cb: CallbackQuery, state: FSMContext, ctx: AppContext, session: AsyncSession) -> None:
    await state.clear()
    await answer_cb(cb)
    text, markup = await platforms_view(ctx, session)
    await edit_or_send(cb, text, markup)


@router.callback_query(CatCb.filter(F.a == "p"))
async def cb_platforms(cb: CallbackQuery, callback_data: CatCb, ctx: AppContext, session: AsyncSession) -> None:
    await answer_cb(cb)
    text, markup = await platforms_view(ctx, session, callback_data.page)
    await edit_or_send(cb, text, markup)


@router.callback_query(CatCb.filter(F.a == "c"))
async def cb_categories(cb: CallbackQuery, callback_data: CatCb, ctx: AppContext, session: AsyncSession) -> None:
    view = await categories_view(ctx, session, callback_data.plat, callback_data.page)
    if view is None:
        await answer_cb(cb, t("expired_button"))
        text, markup = await platforms_view(ctx, session)
    else:
        await answer_cb(cb)
        text, markup = view
    await edit_or_send(cb, text, markup)


@router.callback_query(CatCb.filter(F.a == "l"))
async def cb_services(cb: CallbackQuery, callback_data: CatCb, ctx: AppContext, session: AsyncSession) -> None:
    view = await services_view(ctx, session, callback_data.cat, callback_data.page)
    if view is None:
        await answer_cb(cb, t("expired_button"))
        text, markup = await platforms_view(ctx, session)
    else:
        await answer_cb(cb)
        text, markup = view
    await edit_or_send(cb, text, markup)


@router.callback_query(CatCb.filter(F.a == "s"))
async def cb_search(cb: CallbackQuery, state: FSMContext) -> None:
    await answer_cb(cb)
    await state.set_state(SearchFlow.query)
    await edit_or_send(cb, t("search_prompt"), kb([(t("btn_back"), CatCb(a="p"))]))


@router.message(SearchFlow.query, F.text)
async def search_query(message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession) -> None:
    query = (message.text or "").strip()
    if len(query) > 100:
        await reply(message, t("search_too_long"))
        return
    results = await CatalogService(session).search(query, limit=24)
    if not results:
        await reply(message, t("search_none", query=query), kb([(t("btn_back"), CatCb(a="p"))]))
        return
    await state.clear()
    if query.isdigit() and len(results) == 1:
        text, markup = await service_card(ctx, session, results[0])
        await reply(message, text, markup)
        return
    rows = []
    pricing = PricingService(session, ctx.config, ctx.fx)
    for svc in results[:24]:
        try:
            price = money(ctx.config, await pricing.price_per_1000(svc))
        except FxUnavailableError:
            price = "—"
        rows.append(
            [
                btn(
                    t("catalog_service_line", id=svc.id, name=truncate(svc.display_name, 40), price=price),
                    SvcCb(a="v", id=svc.id),
                )
            ]
        )
    rows.append([btn(t("btn_search"), CatCb(a="s")), btn(t("btn_back"), CatCb(a="p"))])
    await reply(message, t("search_results", query=query), kb_rows(rows))


@router.callback_query(SvcCb.filter(F.a == "v"))
async def cb_service(cb: CallbackQuery, callback_data: SvcCb, ctx: AppContext, session: AsyncSession) -> None:
    svc = await CatalogService(session).get_visible(callback_data.id)
    if svc is None:
        await answer_cb(cb, t("service_unavailable"), alert=True)
        return
    await answer_cb(cb)
    text, markup = await service_card(ctx, session, svc, callback_data.page)
    await edit_or_send(cb, text, markup)


@router.callback_query(SvcCb.filter(F.a == "o"))
async def cb_order_start(
    cb: CallbackQuery, callback_data: SvcCb, state: FSMContext, ctx: AppContext, session: AsyncSession
) -> None:
    svc = await CatalogService(session).get_visible(callback_data.id)
    if svc is None:
        await answer_cb(cb, t("service_unavailable"), alert=True)
        return
    await answer_cb(cb)
    await state.clear()
    await state.set_state(OrderFlow.link)
    await state.update_data(service_id=svc.id)
    await edit_or_send(cb, t("order_ask_link", name=svc.display_name))
