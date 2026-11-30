"""Shared admin helpers: role flags, input prompts, generic text-input dispatcher."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import AdmCb
from app.bot.states import AdminInput
from app.bot.texts import t
from app.bot.utils import answer_cb, edit_or_send, kb, reply
from app.context import AppContext
from app.db.enums import Role
from app.db.models import User

log = logging.getLogger(__name__)

SUPPORT = {"role": Role.SUPPORT.value}
ADMIN = {"role": Role.ADMIN.value}
OWNER = {"role": Role.OWNER.value}


def back_kb(cb_data: AdmCb, label_key: str = "btn_back") -> InlineKeyboardMarkup:
    return kb([(t(label_key), cb_data)])


def parse_decimal(
    text: str | None, *, minimum: Decimal | None = None, maximum: Decimal | None = None
) -> Decimal | None:
    raw = (text or "").strip().replace(",", ".").lstrip("$₹").rstrip("%").strip()
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    if minimum is not None and value < minimum:
        return None
    if maximum is not None and value > maximum:
        return None
    return value


def parse_int(text: str | None, *, minimum: int | None = None, maximum: int | None = None) -> int | None:
    raw = (text or "").strip().replace(",", "").replace(" ", "")
    if not raw.lstrip("-").isdigit() or len(raw) > 18:
        return None
    value = int(raw)
    if minimum is not None and value < minimum:
        return None
    if maximum is not None and value > maximum:
        return None
    return value


async def ask_input(
    cb: CallbackQuery,
    state: FSMContext,
    kind: str,
    prompt: str,
    back: AdmCb,
    **extra: Any,
) -> None:
    await answer_cb(cb)
    await state.clear()
    await state.set_state(AdminInput.value)
    await state.update_data(kind=kind, back=back.pack(), **extra)
    await edit_or_send(cb, prompt + "\n\n" + t("adm_input_cancel_hint"), back_kb(back, "btn_cancel"))


@dataclass
class InputContext:
    message: Message
    state: FSMContext
    ctx: AppContext
    session: AsyncSession
    user: User
    role: Role
    data: dict[str, Any]

    @property
    def text(self) -> str:
        return (self.message.text or "").strip()

    async def say(self, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
        await reply(self.message, text, markup)

    async def invalid(self, hint: str) -> bool:
        back = AdmCb.unpack(self.data["back"]) if self.data.get("back") else AdmCb(s="m")
        await self.say(t("adm_invalid", hint=hint), back_kb(back, "btn_cancel"))
        return False


InputHandler = Callable[[InputContext], Awaitable[bool]]


@dataclass
class InputSpec:
    handler: InputHandler
    role: Role


INPUTS: dict[str, InputSpec] = {}


def admin_input(kind: str, role: Role = Role.ADMIN) -> Callable[[InputHandler], InputHandler]:
    def decorator(func: InputHandler) -> InputHandler:
        INPUTS[kind] = InputSpec(func, role)
        return func

    return decorator


inputs_router = Router(name="admin_inputs")


@inputs_router.message(AdminInput.value, flags=SUPPORT)
async def on_admin_input(
    message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User, role: Role
) -> None:
    data = await state.get_data()
    spec = INPUTS.get(str(data.get("kind")))
    if spec is None:
        await state.clear()
        await reply(message, t("expired_button"))
        return
    if not role.at_least(spec.role):
        await state.clear()
        await reply(message, t("access_denied"))
        return
    done = await spec.handler(InputContext(message, state, ctx, session, user, role, data))
    if done:
        current = await state.get_state()
        latest = await state.get_data()
        # handlers can chain to a follow-up step by changing ``kind``
        if current == AdminInput.value.state and latest.get("kind") == data.get("kind"):
            await state.clear()
