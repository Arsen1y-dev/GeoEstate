"""Time-aware asking prices of other apartments at the same map point."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import exp, isfinite, log
from pathlib import Path
from statistics import median

import pandas as pd

from ml_service.price_features import CITY_OUTLIER_BOUNDS
from parser.schema import (
    describes_fractional_sale,
    describes_room_sale,
    parse_iso_datetime,
)

COLUMNS = {
    "source",
    "offer_id",
    "latitude",
    "longitude",
    "area_total",
    "rooms",
    "floor",
    "parsed_at",
    "last_checked_at",
    "price",
    "is_closed",
    "is_share",
    "description",
}
MAX_AGE = timedelta(days=60)


def read_offers(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, usecols=lambda c: c in COLUMNS, dtype={"offer_id": str}, low_memory=False)


def point(lat, lon):
    return round(float(lat), 4), round(float(lon), 4)


@dataclass(frozen=True, slots=True)
class LocalPrices:
    count: int = 0
    repriced: int = 0
    initial: float = 0
    latest: float = 0

    def adjust(self, base: float, quick: bool, minimum: float, *, refresh: bool = True) -> float:
        if not self.count:
            return base
        estimate = self.latest if refresh else self.initial
        weight = 0.55 if quick else 0.30
        difference = max(-0.35, min(0.35, log(estimate / base)))
        return max(minimum, base * exp(weight * difference))


@dataclass(slots=True)
class Offer:
    area: float
    rooms: int
    floor: int
    initial: float
    # A missing price marks a withdrawal. Replace tuples atomically on live checks.
    history: tuple[tuple[datetime, float | None], ...]


class PriceIndex:
    def __init__(self, city: str, offers: pd.DataFrame):
        self.bounds = CITY_OUTLIER_BOUNDS[city]
        self.by_id = {}
        self.by_point = {}
        required = COLUMNS - {"description", "is_share", "floor", "last_checked_at", "is_closed"}
        if not required.issubset(offers.columns):
            return
        df = offers.copy()
        for col in ("latitude", "longitude", "price", "area_total", "rooms", "floor"):
            df[col] = pd.to_numeric(df.get(col, 0), errors="coerce")
        df = df.dropna(subset=list(required))
        df["floor"] = df.floor.fillna(0)
        parsed = pd.to_datetime(df.parsed_at, utc=True, format="mixed", errors="coerce")
        checked = pd.to_datetime(
            df.get("last_checked_at", parsed), utc=True, format="mixed", errors="coerce"
        )
        df["observed"] = parsed.where(checked.isna() | (parsed >= checked), checked)
        df = df.loc[parsed.notna()].sort_values("observed", kind="stable")
        if "is_share" in df:
            df = df.loc[~df.is_share.astype(str).str.lower().isin(["true", "1", "1.0"])]
        if "description" in df:
            text = df.description.fillna("").str.lower()
            fractions = df.description.where(text.str.contains("/", regex=False)).map(
                describes_fractional_sale
            )
            rooms = text.str.contains("комнат", regex=False)
            df = df.loc[~fractions & ~df.description.where(rooms).map(describes_room_sale)]
        for row in df.itertuples(index=False):
            if not self._valid(row.price, row.area_total):
                continue
            key = (row.source, str(row.offer_id))
            stamp = row.observed.to_pydatetime()
            closed = str(getattr(row, "is_closed", 0)).lower() in {"true", "1", "1.0"}
            if key in self.by_id:
                self.observe(*key, stamp, row.price, closed)
                continue
            offer = Offer(
                row.area_total, row.rooms, row.floor, row.price, ((stamp, None if closed else row.price),)
            )
            self.by_id[key] = offer
            self.by_point.setdefault(point(row.latitude, row.longitude), []).append(offer)

    def _valid(self, price, area):
        b = self.bounds
        return (
            b["min_area"] <= area <= b["max_area"]
            and b["min_price"] <= price <= b["max_price"]
            and b["min_ppm2"] <= price / area <= b["max_ppm2"]
        )

    def observe_record(self, record):
        stamp = parse_iso_datetime(record.get("last_checked_at") or record.get("checked_at"))
        closed = str(record.get("is_closed", 0)).lower() in {"true", "1", "1.0"}
        try:
            price = None if closed else float(record.get("price"))
        except (TypeError, ValueError):
            return
        self.observe(record.get("source"), record.get("offer_id"), stamp, price, closed)

    def observe(self, source, offer_id, stamp, price, closed):
        offer = self.by_id.get((source, str(offer_id)))
        if not offer or not stamp or stamp <= offer.history[0][0]:
            return
        if not closed and (
            price is None or not self._valid(price, offer.area) or not 0.65 <= price / offer.initial <= 1.5
        ):
            return
        entry = (stamp, None if closed else price)
        if entry not in offer.history:
            offer.history = tuple(sorted((*offer.history, entry), key=lambda x: (x[0], x[1] is None)))

    def lookup(self, lat, lon, area, rooms, as_of: datetime, floor: int | None = None) -> LocalPrices:
        if not all(map(isfinite, (lat, lon, area, rooms))) or area <= 0:
            return LocalPrices()
        unique = {}
        for offer in self.by_point.get(point(lat, lon), ()):
            # Exclude even a cross-post of the target with a missing or misreported floor.
            if rooms == offer.rooms and round(offer.area, 1) == round(area, 1):
                continue
            distance = abs(log(offer.area / area))
            if distance > 0.32:
                continue
            last = next((entry for entry in reversed(offer.history) if entry[0] < as_of), None)
            if not last or last[1] is None or as_of - last[0] > MAX_AGE:
                continue
            key = (round(offer.area, 1), offer.rooms, offer.floor)
            if key in unique and unique[key][0] >= last[0]:
                continue
            score = distance + 0.12 * abs(offer.rooms - rooms)
            if floor and isfinite(floor) and offer.floor:
                score += 0.01 * abs(offer.floor - floor)
            scale = (area / offer.area) ** 0.75
            unique[key] = (last[0], score, offer.initial * scale, last[1] * scale)
        if len(unique) < 3:
            return LocalPrices()
        nearest = sorted(unique.values(), key=lambda x: x[1])[:6]
        return LocalPrices(
            len(nearest),
            sum(a != b for _, _, a, b in nearest),
            median(x[2] for x in nearest),
            median(x[3] for x in nearest),
        )
