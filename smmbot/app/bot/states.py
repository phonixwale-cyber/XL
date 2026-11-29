from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class OrderFlow(StatesGroup):
    link = State()
    quantity = State()
    confirm = State()


class SearchFlow(StatesGroup):
    query = State()


class DepositFlow(StatesGroup):
    amount = State()


class TicketFlow(StatesGroup):
    ref = State()
    message = State()
    txhash = State()


class TicketReplyFlow(StatesGroup):
    message = State()


class StaffFlow(StatesGroup):
    reply = State()


class AdminInput(StatesGroup):
    value = State()


class BroadcastFlow(StatesGroup):
    content = State()
    button = State()
    confirm = State()
