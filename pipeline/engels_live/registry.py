"""Exact house membership in a reviewed FNS snapshot; no coordinates."""

from dataclasses import dataclass
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
from stat import S_IMODE
from types import MappingProxyType
from typing import Mapping
from unicodedata import normalize

PUBLISHER = "https://www.nalog.gov.ru/opendata/7707329152-fias/"
SOURCES = {"addr_obj.xml", "adm_hierarchy.xml", "houses.xml", "house_types.xml", "addhouse_types.xml"}
SHA256 = re.compile(r"[a-f0-9]{64}\Z")
GUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
MAX_BYTES = 5_000_000
MAX_HOUSES = 30_000
MAX_SNAPSHOT_AGE = 14
KEY = tuple[str, str, str, str | None, str | None]
CITY = {"энгельс", "г энгельс", "город энгельс", "энгельс г"}
REGION = {"саратовская область", "саратовская обл", "обл саратовская"}
STREET = {
    "ул": "ул", "улица": "ул", "пер": "пер", "переулок": "пер",
    "пр-кт": "пр-кт", "проспект": "пр-кт", "проезд": "проезд", "пр-д": "проезд",
    "наб": "наб", "набережная": "наб", "б-р": "б-р", "бульвар": "б-р",
    "пл": "пл", "площадь": "пл", "туп": "туп", "тупик": "туп", "ш": "ш", "шоссе": "ш",
}
ADDITIONS = {"корпус": "корпус", "корп": "корпус", "к": "корпус", "строение": "строение", "стр": "строение", "с": "строение"}
NUMBER = r"[0-9]+(?:[/\-][0-9]+)?[а-яa-z]?"
HOUSE = re.compile(rf"(?:(?:дом|д) )?({NUMBER})(?:[ ,]*(корпус|корп|к|строение|стр|с) ?({NUMBER}))?")


def norm(value: str) -> str:
    return " ".join(normalize("NFC", value).casefold().replace("ё", "е").split())


def address_key(street, locality, region=None, country=None) -> KEY | None:
    if (not isinstance(street, str) or not street.strip() or len(street) > 400
            or any(ord(c) < 32 or ord(c) == 127 for c in street)):
        return None
    if not isinstance(locality, str) or len(locality) > 40 or norm(locality.replace(".", " ")) not in CITY:
        return None
    if region is not None and (not isinstance(region, str) or len(region) > 50
                               or norm(region.replace(".", " ")) not in REGION):
        return None
    if country is not None and (not isinstance(country, str)
                                or norm(country) not in {"ru", "rus", "рф", "россия", "russian federation"}):
        return None
    parts = [norm(p.replace(".", " ")) for p in street.split(",")]
    if parts and parts[0] in REGION:
        parts.pop(0)
    if parts and parts[0] in CITY:
        parts.pop(0)
    if len(parts) not in (2, 3):
        return None
    words = parts[0].split()
    if len(words) < 2:
        return None
    street_keys = set()
    if words[0] in STREET:
        street_keys.add((STREET[words[0]], " ".join(words[1:])))
    if words[-1] in STREET:
        street_keys.add((STREET[words[-1]], " ".join(words[:-1])))
    number = HOUSE.fullmatch(",".join(parts[1:]))
    if len(street_keys) != 1 or number is None:
        return None
    main, suffix, extra = number.groups()
    return (*next(iter(street_keys)), main, ADDITIONS.get(suffix), extra)



def structured_key(address) -> KEY | None:
    """Reject additional geography instead of silently accepting contradictory fields."""
    names = {"street", "locality", "region", "country", "settlement_type", "municipality"}
    if not isinstance(address, dict) or set(address) - names:
        return None
    optional = {}
    for name in ("region", "country", "settlement_type", "municipality"):
        value = address.get(name)
        if value is not None and (not isinstance(value, str) or len(value) > 100):
            return None
        optional[name] = (value.strip() or None) if value is not None else None
    kind, municipality = optional["settlement_type"], optional["municipality"]
    if kind and norm(kind.replace(".", " ")) not in {"г", "город", "city"}:
        return None
    if municipality and norm(municipality.replace(".", " ")) not in CITY | {
        "городское поселение город энгельс", "энгельсский муниципальный район", "энгельсский район",
    }:
        return None
    return address_key(address.get("street"), address.get("locality"), optional["region"], optional["country"])


def address_label(key: KEY) -> str:
    kind, label, main, suffix, extra = key
    extension = f" {suffix} {extra}" if suffix else ""
    return f"Энгельс, {kind}. {label}, {main}{extension}"



def private_output_parent(output: Path) -> Path:
    """Accept only canonical outputs in a dedicated caller-owned private parent."""
    parent = output.parent
    if (not output.is_absolute() or output.resolve() != output
            or any(p.name in {"raw", "processed", "monitoring"} for p in output.parents)
            or not parent.is_dir() or parent.stat().st_uid != os.getuid()
            or S_IMODE(parent.stat().st_mode) & 0o077):
        raise ValueError("target_requires_a_new_file_in_a_dedicated_private_location")
    return parent


def read_checked(path: Path, limit: int, expected_sha256: str) -> bytes:
    if not SHA256.fullmatch(expected_sha256 or ""):
        raise ValueError("unapproved_digest")
    # No symlink/special-file inputs; a package's digest never authorizes fetches.
    from stat import S_ISREG
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
        if not S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("not_regular_input")
        raw = stream.read(limit + 1)
    if len(raw) > limit or hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("size_or_digest_mismatch")
    return raw


@dataclass(frozen=True)
class House:
    key: KEY
    guid: str
    valid_from: date
    valid_until: date


@dataclass(frozen=True)
class Registry:
    snapshot: date
    sha256: str
    houses: Mapping[KEY, House]

    def current_on(self, observed: date) -> bool:
        return 0 <= (observed - self.snapshot).days <= MAX_SNAPSHOT_AGE

    def lookup(self, key: KEY, observed: date) -> House | None:
        house = self.houses.get(key)
        return house if (house and self.current_on(observed)
                         and house.valid_from <= observed < house.valid_until) else None


def load_index(path: Path, expected_sha256: str, today: date) -> Registry:
    doc = json.loads(read_checked(path, MAX_BYTES, expected_sha256))
    if (not isinstance(doc, dict) or type(doc.get("schema")) is not int or doc["schema"] != 1
            or doc.get("city") != "engels" or doc.get("region") != "64" or doc.get("publisher") != PUBLISHER):
        raise ValueError("invalid_index_provenance")
    source_hashes = doc.get("source_sha256")
    if (not isinstance(source_hashes, dict) or set(source_hashes) != SOURCES
            or not all(isinstance(s, str) and SHA256.fullmatch(s) for s in source_hashes.values())):
        raise ValueError("invalid_registry_sources")
    snapshot = date.fromisoformat(doc["snapshot"])
    houses: dict[KEY, House] = {}
    seen: set[str] = set()
    rows = doc["houses"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_HOUSES:
        raise ValueError("bad_index_size")
    for row in rows:
        kind, label, main, extension, add, guid, start_txt, end_txt = row
        key = (kind, label, main, extension, add)
        if address_key(address_label(key), "Энгельс") != key or key in houses:
            raise ValueError("duplicate_or_malformed_index_address")
        if not GUID.fullmatch(guid or "") or guid in seen:
            raise ValueError("duplicate_or_malformed_index_house")
        start, end = date.fromisoformat(start_txt), date.fromisoformat(end_txt)
        if not start <= snapshot < end:
            raise ValueError("inactive_index_house")
        houses[key] = House(key, guid, start, end)
        seen.add(guid)
    result = Registry(snapshot, expected_sha256, MappingProxyType(houses))
    if not result.current_on(today):
        raise ValueError("stale_or_future_index")
    return result
