"""Staff support desk (private chat): queues, ticket view, reply/note/assign/close/reopen,
quick replies, swipe-replies and on-chain tx verification with one-tap approve."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from decimal import Decimal
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command, Filter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import AdmCb, StTkCb
from app.bot.notifications import deliver_staff_reply, remember_ref
from app.bot.routers.admin.common import InputContext, admin_input
from app.bot.states import StaffFlow
from app.bot.texts import Html, t
from app.bot.utils import (
    PAGE_SIZE,
    answer_cb,
    btn,
    edit_or_send,
    kb,
    kb_rows,
    nav_row,
    pages_count,
    reply,
)
from app.bot.views import TICKET_EMOJI, money, order_status_text
from app.context import AppContext
from app.db.enums import LedgerType, Role, TicketStatus, TransferStatus
from app.db.models import BalanceLedger, Invoice, Order, Ticket, User
from app.payments.base import NETWORK_ASSETS, NETWORK_LABELS, IncomingTransfer
from app.payments.matcher import credit_value
from app.payments.processor import CreditError, PaymentProcessor
from app.services.audit import AuditService
from app.services.fx import PriceUnavailableError
from app.services.support import QUEUES, SupportService
from app.utils.money import fmt_crypto
from app.utils.text import esc, truncate
from app.utils.timeutil import fmt_age, fmt_dt, utcnow

log = logging.getLogger(__name__)
router = Router(name="support_staff")
swipe_router = Router(name="support_staff_swipe")
SUPPORT = {"role": Role.SUPPORT.value}
ADMIN = {"role": Role.ADMIN.value}
VERIFY_TTL = 3600


def queue_label(name: str) -> str:
    return t(f"staff_queue_{name}")


def queues_keyboard(role: Role) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, StTkCb | AdmCb]]] = [
        [(queue_label("unassigned"), StTkCb(a="q", q="unassigned")), (queue_label("mine"), StTkCb(a="q", q="mine"))],
        [(queue_label("open"), StTkCb(a="q", q="open")), (queue_label("closed"), StTkCb(a="q", q="closed"))],
    ]
    if role.at_least(Role.ADMIN):
        rows.append([(t("staff_btn_manage_quick"), StTkCb(a="qrm"))])
    rows.append([(t("btn_back"), AdmCb(s="m"))])
    return kb(*rows)


@router.message(Command("tickets"), flags=SUPPORT)
async def cmd_tickets(message: Message, state: FSMContext, role: Role) -> None:
    await state.clear()
    await reply(message, t("staff_queues_title"), queues_keyboard(role))


@router.callback_query(StTkCb.filter(F.a == "menu"), flags=SUPPORT)
async def cb_queues(cb: CallbackQuery, role: Role) -> None:
    await answer_cb(cb)
    await edit_or_send(cb, t("staff_queues_title"), queues_keyboard(role))


@router.callback_query(StTkCb.filter(F.a == "q"), flags=SUPPORT)
async def cb_queue(cb: CallbackQuery, callback_data: StTkCb, session: AsyncSession, user: User) -> None:
    name = callback_data.q if callback_data.q in QUEUES else "open"
    service = SupportService(session)
    _, total = await service.queue(name, user.id, 0, 1)
    await answer_cb(cb)
    if total == 0:
        await edit_or_send(cb, t("staff_queue_empty", queue=queue_label(name)), kb([(t("btn_back"), StTkCb(a="menu"))]))
        return
    pages = pages_count(total)
    page = min(max(callback_data.page, 0), pages - 1)
    tickets, _ = await service.queue(name, user.id, page * PAGE_SIZE, PAGE_SIZE)
    now = utcnow()
    rows = []
    for tk in tickets:
        owner = await session.get(User, tk.user_id)
        label = t(
            "staff_ticket_line",
            emoji=TICKET_EMOJI[tk.status],
            id=tk.id,
            category=t(f"ticket_cat_{tk.category.value}"),
            user=truncate(owner.display_name if owner else "?", 16),
            age=fmt_age(now - tk.created_at),
        )
        rows.append([btn(label, StTkCb(a="v", id=tk.id))])
    rows.append(nav_row(page, pages, lambda p: StTkCb(a="q", q=name, page=p)))
    rows.append([btn(t("btn_back"), StTkCb(a="menu"))])
    await edit_or_send(cb, t("staff_queue_title", queue=queue_label(name), total=total), kb_rows(rows))


async def staff_ticket_view(
    ctx: AppContext, session: AsyncSession, ticket: Ticket, viewer: User
) -> tuple[str, InlineKeyboardMarkup]:
    owner = await session.get(User, ticket.user_id)
    assert owner is not None
    order_count = int(await session.scalar(select(func.count(Order.id)).where(Order.user_id == owner.id)) or 0)
    deposits = await session.scalar(
        select(func.coalesce(func.sum(BalanceLedger.amount), 0)).where(
            BalanceLedger.user_id == owner.id, BalanceLedger.type == LedgerType.DEPOSIT
        )
    )
    user_card = t(
        "staff_user_card",
        name=owner.display_name,
        username=owner.username or "—",
        tg_id=owner.tg_id,
        balance=money(ctx.config, owner.balance),
        orders=order_count,
        deposits=money(ctx.config, Decimal(deposits or 0)),
    )
    linked = ""
    if ticket.order_id:
        order = await session.get(Order, ticket.order_id)
        if order is not None:
            linked += t(
                "staff_linked_order",
                id=order.id,
                name=order.service_name,
                link=order.link,
                quantity=order.quantity,
                charge=money(ctx.config, order.charge),
                status=order_status_text(order.status),
                provider_id=order.provider_order_id or "—",
            )
    if ticket.invoice_id:
        inv = await session.get(Invoice, ticket.invoice_id)
        if inv is not None:
            linked += t(
                "staff_linked_invoice",
                code=inv.code,
                amount=fmt_crypto(inv.amount, 9),
                asset=NETWORK_ASSETS.get(inv.network, ""),
                network=NETWORK_LABELS.get(inv.network, inv.network),
                status=inv.status.value,
                created=fmt_dt(inv.created_at, ctx.config.tz),
                expires=fmt_dt(inv.expires_at, ctx.config.tz),
            )
    if ticket.tx_hash:
        linked += f"🔗 Tx: <code>{esc(ticket.tx_hash)}</code>\n"
    thread = ""
    for m in (await SupportService(session).messages(ticket.id, include_internal=True))[-20:]:
        author = await session.get(User, m.author_id) if m.author_id else None
        who = (author.display_name if author else "staff") if m.is_staff else (owner.display_name)
        body = m.text or ""
        if m.media_type:
            body = f"[{m.media_type}] {body}".strip()
        thread += t(
            "staff_thread_line",
            who=who,
            date=fmt_dt(m.created_at, ctx.config.tz),
            note=Html(t("staff_note_marker")) if m.is_internal_note else "",
            text=truncate(body, 700),
        )
    assigned = "—"
    if ticket.assigned_to_id:
        staff = await session.get(User, ticket.assigned_to_id)
        assigned = staff.display_name if staff else "?"
    text = t(
        "staff_ticket_view",
        id=ticket.id,
        category=t(f"ticket_cat_{ticket.category.value}"),
        status=t(f"status_{ticket.status.value}"),
        assigned=assigned,
        awaiting=ticket.awaiting,
        user_card=Html(user_card),
        linked=Html(linked),
        thread=Html(thread),
    )
    rows: list[list[tuple[str, StTkCb | AdmCb]]] = []
    if ticket.status == TicketStatus.OPEN:
        rows.append(
            [(t("staff_btn_reply"), StTkCb(a="rp", id=ticket.id)), (t("staff_btn_note"), StTkCb(a="nt", id=ticket.id))]
        )
        row2: list[tuple[str, StTkCb | AdmCb]] = [(t("staff_btn_quick"), StTkCb(a="qr", id=ticket.id))]
        if ticket.assigned_to_id != viewer.id:
            row2.append((t("staff_btn_assign"), StTkCb(a="as", id=ticket.id)))
        rows.append(row2)
        rows.append([(t("staff_btn_close"), StTkCb(a="cl", id=ticket.id))])
    else:
        rows.append([(t("staff_btn_reopen"), StTkCb(a="ro", id=ticket.id))])
    extra: list[tuple[str, StTkCb | AdmCb]] = [(t("staff_btn_profile"), AdmCb(s="us", a="card", id=owner.id))]
    if ticket.tx_hash or ticket.invoice_id:
        extra.append((t("staff_btn_verify"), StTkCb(a="vx", id=ticket.id)))
    rows.append(extra)
    rows.append([(t("staff_btn_queues"), StTkCb(a="menu"))])
    return text, kb(*rows)


async def show_staff_ticket(
    event: Message | CallbackQuery, ctx: AppContext, session: AsyncSession, viewer: User, ticket_id: int
) -> None:
    ticket = await SupportService(session).get(ticket_id)
    if ticket is None:
        if isinstance(event, CallbackQuery):
            await answer_cb(event, t("not_found"), alert=True)
        else:
            await reply(event, t("not_found"))
        return
    text, markup = await staff_ticket_view(ctx, session, ticket, viewer)
    if isinstance(event, CallbackQuery):
        await answer_cb(event)
        sent = await edit_or_send(event, text, markup)
    else:
        sent = await reply(event, text, markup)
    await remember_ref(ctx, sent, ticket.id)


@router.callback_query(StTkCb.filter(F.a == "v"), flags=SUPPORT)
async def cb_ticket(
    cb: CallbackQuery, callback_data: StTkCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    await show_staff_ticket(cb, ctx, session, user, callback_data.id)


@router.callback_query(StTkCb.filter(F.a.in_({"rp", "nt"})), flags=SUPPORT)
async def cb_reply(cb: CallbackQuery, callback_data: StTkCb, state: FSMContext, session: AsyncSession) -> None:
    ticket = await SupportService(session).get(callback_data.id)
    if ticket is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    internal = callback_data.a == "nt"
    await answer_cb(cb)
    await state.clear()
    await state.set_state(StaffFlow.reply)
    await state.update_data(ticket_id=ticket.id, internal=internal)
    key = "staff_ask_note" if internal else "staff_ask_reply"
    if cb.bot is not None:
        await cb.bot.send_message(cb.from_user.id, t(key, id=ticket.id))


async def save_staff_message(
    message: Message, ctx: AppContext, session: AsyncSession, staff: User, ticket: Ticket, internal: bool
) -> bool:
    from app.bot.routers.support_user import extract_content

    content = extract_content(message)
    if content is None:
        await reply(message, t("ticket_message_unsupported"))
        return False
    text, media_type, file_id = content
    service = SupportService(session)
    if ticket.status == TicketStatus.CLOSED and not internal:
        await service.reopen(ticket)
    await service.add_message(
        ticket, staff.id, is_staff=True, internal=internal, text=text, media_type=media_type, file_id=file_id
    )
    if not internal and ticket.assigned_to_id is None:
        await service.assign(ticket, staff.id)
    await session.commit()
    if internal:
        await reply(message, t("staff_note_saved", id=ticket.id))
        return True
    owner = await session.get(User, ticket.user_id)
    delivered = owner is not None and await deliver_staff_reply(ctx, ticket, owner, text, media_type, file_id)
    await reply(
        message,
        t("staff_reply_sent", id=ticket.id) if delivered else t("staff_reply_failed"),
        kb([(t("btn_open_ticket"), StTkCb(a="v", id=ticket.id))]),
    )
    return True


@router.message(StaffFlow.reply, flags=SUPPORT)
async def staff_reply_message(
    message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    data = await state.get_data()
    ticket = await SupportService(session).get(int(data.get("ticket_id", 0)))
    if ticket is None:
        await state.clear()
        await reply(message, t("not_found"))
        return
    if await save_staff_message(message, ctx, session, user, ticket, bool(data.get("internal"))):
        await state.clear()


@router.callback_query(StTkCb.filter(F.a == "as"), flags=SUPPORT)
async def cb_assign(
    cb: CallbackQuery, callback_data: StTkCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    service = SupportService(session)
    ticket = await service.get(callback_data.id)
    if ticket is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    await service.assign(ticket, user.id)
    await session.commit()
    await answer_cb(cb, t("staff_assigned", id=ticket.id))
    text, markup = await staff_ticket_view(ctx, session, ticket, user)
    await edit_or_send(cb, text, markup)


@router.callback_query(StTkCb.filter(F.a.in_({"cl", "ro"})), flags=SUPPORT)
async def cb_close_reopen(
    cb: CallbackQuery, callback_data: StTkCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    service = SupportService(session)
    ticket = await service.get(callback_data.id)
    if ticket is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    owner = await session.get(User, ticket.user_id)
    if callback_data.a == "cl":
        changed = await service.close(ticket, user.id, "staff")
        notice = t("ticket_closed_by_staff", id=ticket.id)
        toast = t("staff_closed", id=ticket.id)
    else:
        changed = await service.reopen(ticket)
        notice = t("ticket_reopened", id=ticket.id)
        toast = t("staff_reopened", id=ticket.id)
    await session.commit()
    await answer_cb(cb, toast)
    if changed and owner is not None:
        await ctx.notifier.to_user(owner.tg_id, notice)
    text, markup = await staff_ticket_view(ctx, session, ticket, user)
    await edit_or_send(cb, text, markup)


@router.callback_query(StTkCb.filter(F.a == "qr"), flags=SUPPORT)
async def cb_quick_list(cb: CallbackQuery, callback_data: StTkCb, session: AsyncSession) -> None:
    replies = await SupportService(session).quick_replies()
    await answer_cb(cb)
    if not replies:
        await edit_or_send(cb, t("staff_quick_empty"), kb([(t("btn_back"), StTkCb(a="v", id=callback_data.id))]))
        return
    rows = [[btn(truncate(r.title, 40), StTkCb(a="qs", id=callback_data.id, x=r.id))] for r in replies[:30]]
    rows.append([btn(t("btn_back"), StTkCb(a="v", id=callback_data.id))])
    await edit_or_send(cb, t("staff_quick_title", id=callback_data.id), kb_rows(rows))


@router.callback_query(StTkCb.filter(F.a == "qs"), flags=SUPPORT)
async def cb_quick_send(
    cb: CallbackQuery, callback_data: StTkCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    service = SupportService(session)
    ticket = await service.get(callback_data.id)
    quick = next((r for r in await service.quick_replies() if r.id == callback_data.x), None)
    if ticket is None or quick is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    if ticket.status == TicketStatus.CLOSED:
        await service.reopen(ticket)
    await service.add_message(ticket, user.id, is_staff=True, text=quick.text)
    if ticket.assigned_to_id is None:
        await service.assign(ticket, user.id)
    await session.commit()
    owner = await session.get(User, ticket.user_id)
    delivered = owner is not None and await deliver_staff_reply(ctx, ticket, owner, quick.text, None, None)
    await answer_cb(cb, t("staff_reply_sent", id=ticket.id) if delivered else t("staff_reply_failed"))
    text, markup = await staff_ticket_view(ctx, session, ticket, user)
    await edit_or_send(cb, text, markup)


# ------------------------------------------------------------------ quick reply management (admin)
@router.callback_query(StTkCb.filter(F.a == "qrm"), flags=ADMIN)
async def cb_quick_manage(cb: CallbackQuery, session: AsyncSession) -> None:
    replies = await SupportService(session).quick_replies()
    await answer_cb(cb)
    rows = [[btn(f"🗑 {truncate(r.title, 40)}", StTkCb(a="qrd", x=r.id))] for r in replies[:30]]
    rows.append([btn(t("staff_quick_add"), StTkCb(a="qra"))])
    rows.append([btn(t("btn_back"), StTkCb(a="menu"))])
    await edit_or_send(cb, t("staff_quick_manage"), kb_rows(rows))


@router.callback_query(StTkCb.filter(F.a == "qra"), flags=ADMIN)
async def cb_quick_add(cb: CallbackQuery, state: FSMContext) -> None:
    from app.bot.states import AdminInput

    await answer_cb(cb)
    await state.set_state(AdminInput.value)
    await state.update_data(kind="quick_add")
    await edit_or_send(cb, t("staff_quick_ask"), kb([(t("btn_cancel"), StTkCb(a="qrm"))]))


@router.callback_query(StTkCb.filter(F.a == "qrd"), flags=ADMIN)
async def cb_quick_delete(cb: CallbackQuery, callback_data: StTkCb, session: AsyncSession, user: User) -> None:
    deleted = await SupportService(session).delete_quick_reply(callback_data.x)
    if deleted:
        await AuditService(session).log(user.id, "quick_reply_delete", f"quick:{callback_data.x}")
    await session.commit()
    await answer_cb(cb, t("staff_quick_deleted") if deleted else t("not_found"))
    await cb_quick_manage(cb, session)


# ------------------------------------------------------------------ tx verification
def _transfer_to_json(tr: IncomingTransfer) -> dict[str, Any]:
    return {
        "network": tr.network,
        "tx_id": tr.tx_id,
        "sub_index": tr.sub_index,
        "to": tr.to_address,
        "from": tr.from_address,
        "contract": tr.token_contract,
        "amount": str(tr.amount),
        "time": tr.block_time.isoformat(),
        "comment": tr.comment,
    }


def _transfer_from_json(d: dict[str, Any]) -> IncomingTransfer:
    return IncomingTransfer(
        network=d["network"],
        tx_id=d["tx_id"],
        sub_index=d["sub_index"],
        to_address=d["to"],
        from_address=d["from"],
        token_contract=d["contract"],
        amount=Decimal(d["amount"]),
        block_time=datetime.fromisoformat(d["time"]),
        comment=d.get("comment"),
    )


@router.callback_query(StTkCb.filter(F.a == "vx"), flags=SUPPORT)
async def cb_verify(
    cb: CallbackQuery, callback_data: StTkCb, ctx: AppContext, session: AsyncSession, role: Role
) -> None:
    ticket = await SupportService(session).get(callback_data.id)
    if ticket is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    back = kb([(t("btn_back"), StTkCb(a="v", id=ticket.id))])
    if not ticket.tx_hash:
        await answer_cb(cb, t("staff_verify_none"), alert=True)
        return
    invoice = await session.get(Invoice, ticket.invoice_id) if ticket.invoice_id else None
    candidates = [invoice.network] if invoice else [n for n in ("trc20", "bep20", "ton") if n in ctx.networks]
    await answer_cb(cb)
    found: list[IncomingTransfer] = []
    errors: list[str] = []
    checked: list[str] = []
    for name in candidates:
        network = ctx.networks.get(name)
        if network is None:
            continue
        checked.append(network.label)
        try:
            found.extend(await network.lookup_tx(ticket.tx_hash))
        except Exception as exc:
            errors.append(f"{network.label}: {exc}")
    if not found:
        text = (
            t("staff_verify_error", error="; ".join(errors))
            if errors and not checked
            else t("staff_verify_not_found", network=", ".join(checked) or "—")
        )
        if errors:
            text += "\n" + esc("; ".join(errors)[:500])
        await edit_or_send(cb, text, back)
        return
    processor = PaymentProcessor(session, ctx.config, ctx.fx, ctx.prices)
    lines: list[str] = []
    approve_rows: list[list[tuple[str, StTkCb]]] = []
    for idx, tr in enumerate(found[:5]):
        network = ctx.networks[tr.network]
        status = await processor.existing_status(tr)
        used = status in (TransferStatus.MATCHED, TransferStatus.MANUALLY_CREDITED)
        right_asset = network.contract == "" or (tr.token_contract or "").lower() == network.contract.lower()
        amount_ok = invoice is not None and tr.amount == invoice.amount
        time_ok = invoice is not None and invoice.created_at <= tr.block_time <= max(
            invoice.reserved_until, invoice.expires_at
        )

        def mark(ok: bool) -> str:
            return "✅" if ok else "❌"

        lines.append(f"<b>Transfer {idx + 1}</b>")
        lines.append(
            t(
                "staff_verify_line",
                ok=mark(network.is_our_address(tr.to_address)),
                label="Our address",
                value=tr.to_address,
            )
        )
        lines.append(
            t("staff_verify_line", ok=mark(right_asset), label="Asset", value=tr.token_contract or network.asset)
        )
        lines.append(
            t(
                "staff_verify_line",
                ok=mark(amount_ok or invoice is None),
                label="Amount",
                value=f"{fmt_crypto(tr.amount, 9)} {network.asset}"
                + (f" (invoice {fmt_crypto(invoice.amount, 9)})" if invoice else ""),
            )
        )
        lines.append(
            t(
                "staff_verify_line",
                ok=mark(time_ok or invoice is None),
                label="Time",
                value=fmt_dt(tr.block_time, ctx.config.tz),
            )
        )
        lines.append(t("staff_verify_line", ok=mark(not used), label="Already used", value="yes" if used else "no"))
        if not used and right_asset and role.at_least(Role.ADMIN):
            rate = invoice.rate if invoice else None
            if rate is None:
                try:
                    rate = await ctx.prices.rate_in_shop(session, ctx.fx, network.asset)
                except PriceUnavailableError:
                    rate = None
            if rate is not None:
                amount = credit_value(tr.amount, rate)
                if amount > 0:
                    approve_rows.append(
                        [
                            (
                                t("staff_btn_approve", amount=money(ctx.config, amount)),
                                StTkCb(a="ap", id=ticket.id, x=idx),
                            )
                        ]
                    )
    await ctx.redis.set(f"verify:{ticket.id}", json.dumps([_transfer_to_json(tr) for tr in found[:5]]), ex=VERIFY_TTL)
    text = t("staff_verify_result", network=", ".join(checked), tx=ticket.tx_hash, lines=Html("\n".join(lines)))
    await edit_or_send(cb, text, kb(*approve_rows, [(t("btn_back"), StTkCb(a="v", id=ticket.id))]))


@router.callback_query(StTkCb.filter(F.a == "ap"), flags=ADMIN)
async def cb_approve(
    cb: CallbackQuery, callback_data: StTkCb, ctx: AppContext, session: AsyncSession, user: User, role: Role
) -> None:
    ticket = await SupportService(session).get(callback_data.id)
    raw = await ctx.redis.get(f"verify:{callback_data.id}")
    if ticket is None or raw is None:
        await answer_cb(cb, t("expired_button"), alert=True)
        return
    items = json.loads(raw)
    if not 0 <= callback_data.x < len(items):
        await answer_cb(cb, t("expired_button"), alert=True)
        return
    transfer = _transfer_from_json(items[callback_data.x])
    network = ctx.networks.get(transfer.network)
    owner = await session.get(User, ticket.user_id)
    invoice = await session.get(Invoice, ticket.invoice_id) if ticket.invoice_id else None
    if network is None or owner is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    try:
        rate = invoice.rate if invoice else await ctx.prices.rate_in_shop(session, ctx.fx, network.asset)
    except PriceUnavailableError as exc:
        await answer_cb(cb, t("staff_approve_failed", reason=str(exc))[:190], alert=True)
        return
    amount = credit_value(transfer.amount, rate)
    try:
        outcome = await PaymentProcessor(session, ctx.config, ctx.fx, ctx.prices).credit_verified(
            transfer, owner, amount, user.id, invoice
        )
    except CreditError as exc:
        await session.rollback()
        await answer_cb(cb, t("staff_approve_failed", reason=str(exc))[:190], alert=True)
        return
    await AuditService(session).log(
        user.id,
        "deposit_approve_tx",
        f"ticket:{ticket.id}",
        after={"tx": transfer.tx_id, "amount": str(amount), "user": owner.tg_id},
    )
    await session.commit()
    await answer_cb(cb, t("staff_approved", amount=money(ctx.config, amount))[:190], alert=True)
    from app.payments.watcher import notify_outcome

    await notify_outcome(ctx, network, transfer, outcome)
    if role == Role.ADMIN:
        await ctx.notifier.to_owners(
            t(
                "alert_admin_approved_deposit",
                admin=user.display_name,
                amount=money(ctx.config, amount),
                tg_id=owner.tg_id,
                ticket=ticket.id,
            )
        )
    await edit_or_send(
        cb, t("staff_approved", amount=money(ctx.config, amount)), kb([(t("btn_back"), StTkCb(a="v", id=ticket.id))])
    )


# ------------------------------------------------------------------ swipe replies
class StaffTicketReply(Filter):
    """Staff swipe-replied to a ticket message the bot sent them."""

    async def __call__(self, message: Message, session: AsyncSession, role: Role) -> bool | dict[str, int]:
        if message.reply_to_message is None or not role.at_least(Role.SUPPORT):
            return False
        ticket_id = await SupportService(session).ticket_for_ref(message.chat.id, message.reply_to_message.message_id)
        if ticket_id is None:
            return False
        return {"ticket_id": ticket_id}


@swipe_router.message(StaffTicketReply())
async def staff_swipe_reply(
    message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User, ticket_id: int
) -> None:
    ticket = await SupportService(session).get(ticket_id)
    if ticket is None or ticket.user_id == user.id:
        if ticket is not None and ticket.user_id == user.id:
            return await _own_ticket_reply(message, ctx, session, user, ticket)
        await reply(message, t("staff_swipe_unknown"))
        return None
    await state.clear()
    await save_staff_message(message, ctx, session, user, ticket, internal=False)
    return None


async def _own_ticket_reply(
    message: Message, ctx: AppContext, session: AsyncSession, user: User, ticket: Ticket
) -> None:
    from app.bot.routers.support_user import add_user_reply

    await add_user_reply(message, ctx, session, user, ticket)


@admin_input("quick_add")
async def input_quick_add(ic: InputContext) -> bool:
    title, sep, body = ic.text.partition("|")
    title, body = title.strip(), body.strip()
    if not sep or not title or not body or len(title) > 64 or len(body) > 3000:
        return await ic.invalid(t("staff_quick_bad"))
    qr = await SupportService(ic.session).add_quick_reply(title, body)
    await AuditService(ic.session).log(ic.user.id, "quick_reply_add", f"quick:{qr.id}", after={"title": title})
    await ic.session.commit()
    await ic.say(t("staff_quick_added"), kb([(t("btn_back"), StTkCb(a="qrm"))]))
    return True
