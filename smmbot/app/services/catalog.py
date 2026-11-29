"""Catalog: platform/category derivation, provider sync and customer-facing queries."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import DisabledReason
from app.db.models import Category, ProviderService, ShopService
from app.provider.client import ProviderServiceInfo
from app.utils.timeutil import utcnow

log = logging.getLogger(__name__)

OTHER = "Other"

PLATFORM_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Instagram", re.compile(r"\b(instagram|insta|ig)\b", re.I)),
    ("YouTube", re.compile(r"\b(youtube|yt|you tube)\b", re.I)),
    ("TikTok", re.compile(r"\b(tiktok|tik tok|tik-tok)\b", re.I)),
    ("Telegram", re.compile(r"\b(telegram|tg)\b", re.I)),
    ("Facebook", re.compile(r"\b(facebook|fb)\b", re.I)),
    (
        "X/Twitter",
        re.compile(
            r"\b(twitter|tweets?|retweets?)\b|\bx\.com\b|^x\b|\bx (followers|likes|views|reposts?|impressions)\b", re.I
        ),
    ),
    ("Spotify", re.compile(r"\bspotify\b", re.I)),
    ("Threads", re.compile(r"\bthreads\b", re.I)),
    ("LinkedIn", re.compile(r"\blinked ?in\b", re.I)),
    ("Twitch", re.compile(r"\btwitch\b", re.I)),
    ("Discord", re.compile(r"\bdiscord\b", re.I)),
    ("Reddit", re.compile(r"\breddit\b", re.I)),
    ("Snapchat", re.compile(r"\bsnap ?chat\b", re.I)),
    ("Pinterest", re.compile(r"\bpinterest\b", re.I)),
    ("SoundCloud", re.compile(r"\bsound ?cloud\b", re.I)),
    ("Kick", re.compile(r"\bkick\b", re.I)),
    ("WhatsApp", re.compile(r"\bwhats ?app\b", re.I)),
    ("Quora", re.compile(r"\bquora\b", re.I)),
    ("Apple Music", re.compile(r"\bapple music\b", re.I)),
    ("Deezer", re.compile(r"\bdeezer\b", re.I)),
    ("Shazam", re.compile(r"\bshazam\b", re.I)),
    ("Clubhouse", re.compile(r"\bclubhouse\b", re.I)),
    ("Likee", re.compile(r"\blikee\b", re.I)),
    ("Google", re.compile(r"\bgoogle\b", re.I)),
    ("Website Traffic", re.compile(r"\b(website|web traffic|traffic)\b", re.I)),
]

CATEGORY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Story Views", re.compile(r"\bstor(y|ies)\b", re.I)),
    ("Live", re.compile(r"\blive\b", re.I)),
    ("Comments", re.compile(r"\bcomments?\b", re.I)),
    ("Followers", re.compile(r"\bfollow(ers?)?\b", re.I)),
    ("Subscribers", re.compile(r"\bsubscrib(ers?|e)\b|\bsubs\b", re.I)),
    ("Members", re.compile(r"\bmembers?\b|\bjoins?\b", re.I)),
    ("Reactions", re.compile(r"\breactions?\b", re.I)),
    ("Likes", re.compile(r"\blikes?\b|\bhearts?\b", re.I)),
    ("Watch Time", re.compile(r"\bwatch ?time\b|\bwatch hours\b", re.I)),
    ("Views", re.compile(r"\bviews?\b", re.I)),
    ("Plays", re.compile(r"\b(plays?|streams?|listeners?)\b", re.I)),
    ("Shares", re.compile(r"\b(shares?|reposts?|retweets?)\b", re.I)),
    ("Saves", re.compile(r"\bsaves?\b", re.I)),
    ("Impressions", re.compile(r"\b(impressions?|reach)\b", re.I)),
    ("Votes", re.compile(r"\b(votes?|poll)\b", re.I)),
]


def detect_platform(name: str, category: str | None = None) -> str:
    for text in (category, name):
        if not text:
            continue
        for platform, pattern in PLATFORM_PATTERNS:
            if pattern.search(text):
                return platform
    return OTHER


def detect_category(name: str) -> str:
    for cat, pattern in CATEGORY_PATTERNS:
        if pattern.search(name):
            return cat
    return OTHER


def derive_platform_category(info: ProviderServiceInfo) -> tuple[str, str]:
    platform = detect_platform(info.name, info.category)
    category = info.category.strip()[:200] if info.category else detect_category(info.name)
    return platform, category


def platform_key(platform: str) -> str:
    """Short stable token for callback data."""
    return hashlib.sha1(platform.encode(), usedforsecurity=False).hexdigest()[:8]


def is_supported_type(service_type: str | None) -> bool:
    return service_type is None or service_type.strip().lower() == "default"


@dataclass(slots=True)
class SyncResult:
    total: int = 0
    created: int = 0
    updated: int = 0
    removed: int = 0
    restored: int = 0
    unsupported: int = 0
    price_changes: list[tuple[int, Decimal, Decimal]] = field(default_factory=list)


def _visible_filter() -> list[object]:
    return [ShopService.enabled.is_(True), ProviderService.is_available.is_(True), Category.enabled.is_(True)]


class CatalogService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ------------------------------------------------------------------ sync
    async def _get_or_create_category(
        self, platform: str, name: str, cache: dict[tuple[str, str], Category]
    ) -> Category:
        key = (platform, name)
        if key in cache:
            return cache[key]
        cat = (
            await self.session.execute(select(Category).where(Category.platform == platform, Category.name == name))
        ).scalar_one_or_none()
        if cat is None:
            cat = Category(platform=platform, name=name, display_name=name, enabled=True)
            self.session.add(cat)
            await self.session.flush()
        cache[key] = cat
        return cat

    async def sync(self, services: list[ProviderServiceInfo], now: datetime | None = None) -> SyncResult:
        now = now or utcnow()
        result = SyncResult(total=len(services))
        existing = {p.provider_id: p for p in (await self.session.execute(select(ProviderService))).scalars().all()}
        shop_by_provider = {
            s.provider_service_id: s for s in (await self.session.execute(select(ShopService))).scalars().all()
        }
        cat_cache: dict[tuple[str, str], Category] = {}
        seen: set[int] = set()
        for info in services:
            seen.add(info.id)
            supported = is_supported_type(info.type)
            prov = existing.get(info.id)
            if prov is None:
                prov = ProviderService(
                    provider_id=info.id,
                    name=info.name,
                    type=info.type,
                    category=info.category,
                    rate=info.rate,
                    min_qty=info.min,
                    max_qty=info.max,
                    refill=info.refill,
                    cancel=info.cancel,
                    description=info.description,
                    raw=info.raw,
                    is_available=True,
                    last_seen_at=now,
                )
                self.session.add(prov)
                await self.session.flush()
                platform, cat_name = derive_platform_category(info)
                cat = await self._get_or_create_category(platform, cat_name, cat_cache)
                shop = ShopService(
                    provider_service_id=prov.id,
                    category_id=cat.id,
                    display_name=info.name[:256],
                    description=info.description,
                    enabled=supported,
                    disabled_reason=None if supported else DisabledReason.UNSUPPORTED_TYPE,
                )
                self.session.add(shop)
                result.created += 1
                if not supported:
                    result.unsupported += 1
                continue

            if prov.rate != info.rate:
                result.price_changes.append((prov.provider_id, prov.rate, info.rate))
                prov.previous_rate = prov.rate
                prov.rate = info.rate
                prov.rate_changed_at = now
            prov.name = info.name
            prov.type = info.type
            prov.category = info.category
            prov.min_qty = info.min
            prov.max_qty = info.max
            prov.refill = info.refill
            prov.cancel = info.cancel
            prov.description = info.description
            prov.raw = info.raw
            prov.last_seen_at = now
            shop_row = shop_by_provider.get(prov.id)
            if not prov.is_available:
                prov.is_available = True
                result.restored += 1
                if shop_row and shop_row.disabled_reason == DisabledReason.PROVIDER_REMOVED and supported:
                    shop_row.enabled = True
                    shop_row.disabled_reason = None
            if shop_row and not supported and shop_row.enabled:
                shop_row.enabled = False
                shop_row.disabled_reason = DisabledReason.UNSUPPORTED_TYPE
                result.unsupported += 1
            result.updated += 1

        for provider_id, prov in existing.items():
            if provider_id in seen or not prov.is_available:
                continue
            prov.is_available = False
            shop_row = shop_by_provider.get(prov.id)
            if shop_row and shop_row.enabled:
                shop_row.enabled = False
                shop_row.disabled_reason = DisabledReason.PROVIDER_REMOVED
            result.removed += 1
        await self.session.flush()
        return result

    async def disable_invalid_service(self, shop_service_id: int) -> None:
        svc = await self.session.get(ShopService, shop_service_id)
        if svc is not None:
            svc.enabled = False
            svc.disabled_reason = DisabledReason.INVALID_SERVICE
            await self.session.flush()

    # ------------------------------------------------------------------ queries
    def _visible_services(self) -> Select[Any]:
        return (
            select(ShopService).join(ShopService.provider_service).join(ShopService.category).where(*_visible_filter())  # type: ignore[arg-type]
        )

    async def platforms(self) -> list[str]:
        stmt = (
            select(Category.platform)
            .join(ShopService, ShopService.category_id == Category.id)
            .join(ProviderService, ProviderService.id == ShopService.provider_service_id)
            .where(*_visible_filter())  # type: ignore[arg-type]
            .group_by(Category.platform)
        )
        names = list((await self.session.execute(stmt)).scalars().all())
        return sorted(names, key=lambda n: (n == OTHER, n.lower()))

    async def all_platforms(self) -> list[str]:
        names = list((await self.session.execute(select(Category.platform).distinct())).scalars().all())
        return sorted(names, key=lambda n: (n == OTHER, n.lower()))

    async def resolve_platform(self, key: str, *, include_hidden: bool = False) -> str | None:
        names = await (self.all_platforms() if include_hidden else self.platforms())
        for name in names:
            if platform_key(name) == key:
                return name
        return None

    async def categories(self, platform: str) -> list[Category]:
        stmt = (
            select(Category)
            .join(ShopService, ShopService.category_id == Category.id)
            .join(ProviderService, ProviderService.id == ShopService.provider_service_id)
            .where(Category.platform == platform, *_visible_filter())  # type: ignore[arg-type]
            .group_by(Category.id)
            .order_by(Category.sort_order, Category.display_name)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def all_categories(self, platform: str) -> list[Category]:
        stmt = (
            select(Category).where(Category.platform == platform).order_by(Category.sort_order, Category.display_name)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def services_in_category(self, category_id: int) -> list[ShopService]:
        stmt = (
            self._visible_services()
            .where(ShopService.category_id == category_id)
            .order_by(ShopService.sort_order, ProviderService.rate, ShopService.id)
        )
        return list((await self.session.execute(stmt)).scalars().unique().all())

    async def all_services_in_category(self, category_id: int) -> list[ShopService]:
        stmt = (
            select(ShopService)
            .where(ShopService.category_id == category_id)
            .order_by(ShopService.sort_order, ShopService.id)
        )
        return list((await self.session.execute(stmt)).scalars().unique().all())

    async def get_visible(self, shop_service_id: int) -> ShopService | None:
        stmt = self._visible_services().where(ShopService.id == shop_service_id)
        return (await self.session.execute(stmt)).scalars().unique().one_or_none()

    async def get(self, shop_service_id: int) -> ShopService | None:
        return await self.session.get(ShopService, shop_service_id)

    async def search(self, query: str, *, include_hidden: bool = False, limit: int = 50) -> list[ShopService]:
        query = query.strip()[:100]
        base = (
            select(ShopService).join(ShopService.provider_service).join(ShopService.category)
            if include_hidden
            else self._visible_services()
        )
        if query.isdigit():
            stmt = base.where(ShopService.id == int(query))
        else:
            words = [w for w in query.split() if w][:5]
            if not words:
                return []
            conds = [
                or_(
                    ShopService.display_name.ilike(f"%{w}%"),
                    Category.display_name.ilike(f"%{w}%"),
                    Category.platform.ilike(f"%{w}%"),
                )
                for w in words
            ]
            stmt = base.where(and_(*conds)).order_by(ShopService.id).limit(limit)
        return list((await self.session.execute(stmt)).scalars().unique().all())

    async def counts(self) -> dict[str, int]:
        total = await self.session.scalar(select(func.count(ShopService.id))) or 0
        visible = (
            await self.session.scalar(
                select(func.count(ShopService.id))
                .join(ShopService.provider_service)
                .join(ShopService.category)
                .where(*_visible_filter())  # type: ignore[arg-type]
            )
            or 0
        )
        unavailable = (
            await self.session.scalar(
                select(func.count(ProviderService.id)).where(ProviderService.is_available.is_(False))
            )
            or 0
        )
        return {"total": int(total), "visible": int(visible), "unavailable": int(unavailable)}

    async def recent_price_changes(self, limit: int = 30) -> list[ProviderService]:
        stmt = (
            select(ProviderService)
            .where(ProviderService.rate_changed_at.is_not(None))
            .order_by(ProviderService.rate_changed_at.desc())
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def shop_service_for_provider(self, provider_service_id: int) -> ShopService | None:
        stmt = select(ShopService).where(ShopService.provider_service_id == provider_service_id)
        return (await self.session.execute(stmt)).scalars().unique().one_or_none()

    async def move_service(self, service: ShopService, platform: str, category_name: str) -> Category:
        cat = await self._get_or_create_category(platform.strip()[:32], category_name.strip()[:200], {})
        service.category_id = cat.id
        await self.session.flush()
        await self.session.refresh(service)
        return cat
