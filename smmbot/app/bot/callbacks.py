"""CallbackData factories. Every packed value must stay ≤ 64 bytes (enforced by tests)."""

from __future__ import annotations

from aiogram.filters.callback_data import CallbackData


class MenuCb(CallbackData, prefix="m"):
    a: str  # home | deposit | orders | support | profile | help | faq | ref | catalog


class CatCb(CallbackData, prefix="c"):
    a: str  # p (platforms) | c (categories) | l (service list) | s (search prompt)
    plat: str = ""
    cat: int = 0
    page: int = 0


class SvcCb(CallbackData, prefix="s"):
    a: str  # v (view) | o (order)
    id: int
    page: int = 0


class OrdCb(CallbackData, prefix="o"):
    a: str  # cf (confirm) | cx (cancel)
    tok: str


class MyOrdCb(CallbackData, prefix="mo"):
    a: str  # l (list) | v (view) | r (refresh) | rf (refill request) | cn (cancel request)
    id: int = 0
    page: int = 0


class DepCb(CallbackData, prefix="d"):
    a: str  # menu | net | amt | own | paid | cx | prob | hist
    net: str = ""
    amt: str = ""
    inv: int = 0


class TkCb(CallbackData, prefix="t"):
    a: str  # menu | new | cat | skip | list | v | rp | cl
    id: int = 0
    cat: str = ""
    page: int = 0


class StTkCb(CallbackData, prefix="st"):
    a: str  # q | v | rp | nt | as | cl | ro | up | qr | qs | vx | ap | qra | qrd
    id: int = 0
    q: str = ""
    page: int = 0
    x: int = 0


class AdmCb(CallbackData, prefix="a"):
    s: str  # section
    a: str = ""  # action
    id: int = 0
    page: int = 0
    v: str = ""


ALL_FACTORIES: list[type[CallbackData]] = [MenuCb, CatCb, SvcCb, OrdCb, MyOrdCb, DepCb, TkCb, StTkCb, AdmCb]
