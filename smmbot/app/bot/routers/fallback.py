"""Last-resort handlers: unexpected input inside a flow re-prompts with a hint; never silent."""

from __future__ import annotations

from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot.states import (
    AdminInput,
    BroadcastFlow,
    DepositFlow,
    OrderFlow,
    SearchFlow,
    StaffFlow,
    TicketFlow,
    TicketReplyFlow,
)
from app.bot.texts import t
from app.bot.utils import answer_cb, main_menu_kb, reply

router = Router(name="fallback")

STATE_HINTS: dict[str | None, str] = {
    OrderFlow.link.state: "hint_link",
    OrderFlow.quantity.state: "hint_quantity",
    OrderFlow.confirm.state: "use_buttons",
    SearchFlow.query.state: "search_prompt",
    DepositFlow.amount.state: "hint_amount",
    TicketFlow.ref.state: "hint_text",
    TicketFlow.txhash.state: "hint_text",
    TicketFlow.message.state: "hint_ticket",
    TicketReplyFlow.message.state: "hint_ticket",
    StaffFlow.reply.state: "hint_ticket",
    AdminInput.value.state: "hint_text",
    BroadcastFlow.content.state: "hint_ticket",
    BroadcastFlow.button.state: "hint_text",
    BroadcastFlow.confirm.state: "use_buttons",
}


@router.message()
async def fallback_message(message: Message, state: FSMContext) -> None:
    current = await state.get_state()
    if current is None:
        await reply(message, t("unknown_input"), main_menu_kb())
        return
    await reply(message, t(STATE_HINTS.get(current, "use_buttons")))


@router.callback_query()
async def fallback_callback(cb: CallbackQuery) -> None:
    await answer_cb(cb, t("expired_button"))
