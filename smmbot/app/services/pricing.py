"""Pricing: provider INR rate → shop price with margin, floors, rounding and a loss guard."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import ShopService
from app.services.fx import FxService
from app.services.settings import SettingsService
from app.utils.money import CENT, round_up

PRICE_PLACES = Decimal("0.0001")
HUNDRED = Decimal(100)
THOUSAND = Decimal(1000)


class PricingLossError(Exception):
    """The computed charge would not cover the provider cost."""

    def __init__(self, quote: Quote) -> None:
        super().__init__(f"charge {quote.charge} <= cost {quote.cost}")
        self.quote = quote


@dataclass(frozen=True, slots=True)
class Quote:
    shop_service_id: int
    quantity: int
    currency: str
    provider_rate: Decimal
    fx_rate: Decimal
    margin: Decimal
    price_per_1000: Decimal
    charge: Decimal
    cost: Decimal

    @property
    def profit(self) -> Decimal:
        return self.charge - self.cost


def resolve_margin(service_margin: Decimal | None, category_margin: Decimal | None, global_margin: Decimal) -> Decimal:
    if service_margin is not None:
        return service_margin
    if category_margin is not None:
        return category_margin
    return global_margin


def compute_price_per_1000(provider_rate: Decimal, fx: Decimal, margin: Decimal, floor: Decimal) -> Decimal:
    raw = provider_rate * fx * (1 + margin / HUNDRED)
    price = round_up(raw, PRICE_PLACES)
    return max(price, round_up(floor, PRICE_PLACES)) if floor > 0 else price


def compute_charge(price_per_1000: Decimal, quantity: int, min_charge: Decimal) -> Decimal:
    charge = round_up(price_per_1000 * quantity / THOUSAND, CENT)
    if charge <= 0:
        charge = CENT
    if min_charge > 0:
        charge = max(charge, round_up(min_charge, CENT))
    return charge


def compute_cost(provider_rate: Decimal, fx: Decimal, quantity: int) -> Decimal:
    return provider_rate * fx * quantity / THOUSAND


def build_quote(
    *,
    shop_service_id: int,
    quantity: int,
    currency: str,
    provider_rate: Decimal,
    fx: Decimal,
    margin: Decimal,
    min_price_per_1000: Decimal,
    min_charge: Decimal,
) -> Quote:
    price = compute_price_per_1000(provider_rate, fx, margin, min_price_per_1000)
    charge = compute_charge(price, quantity, min_charge)
    cost = compute_cost(provider_rate, fx, quantity)
    return Quote(
        shop_service_id=shop_service_id,
        quantity=quantity,
        currency=currency,
        provider_rate=provider_rate,
        fx_rate=fx,
        margin=margin,
        price_per_1000=price,
        charge=charge,
        cost=cost,
    )


class PricingService:
    def __init__(self, session: AsyncSession, config: Settings, fx: FxService) -> None:
        self.session = session
        self.config = config
        self.fx = fx
        self.settings = SettingsService(session, config)

    async def margin_for(self, service: ShopService) -> Decimal:
        return resolve_margin(
            service.margin_percent, service.category.margin_percent, await self.settings.margin_percent()
        )

    async def price_per_1000(self, service: ShopService) -> Decimal:
        fx = await self.fx.inr_to_shop(self.session)
        margin = await self.margin_for(service)
        floor = await self.settings.min_price_per_1000()
        return compute_price_per_1000(service.provider_service.rate, fx, margin, floor)

    async def quote(self, service: ShopService, quantity: int, *, check_loss: bool = True) -> Quote:
        fx = await self.fx.inr_to_shop(self.session)
        quote = build_quote(
            shop_service_id=service.id,
            quantity=quantity,
            currency=self.config.shop_currency,
            provider_rate=service.provider_service.rate,
            fx=fx,
            margin=await self.margin_for(service),
            min_price_per_1000=await self.settings.min_price_per_1000(),
            min_charge=await self.settings.min_order_charge(),
        )
        if check_loss and quote.charge <= quote.cost:
            raise PricingLossError(quote)
        return quote
