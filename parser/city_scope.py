"""Conservative locality evidence for isolating the Saratov and Engels markets.

The collector's configured `offer.city`, broad region name, and listing URL alone
are not positive proof that a listing belongs to Engels.
"""

import json
from contextlib import closing
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit

_CITY = {'москва': 'moscow', 'санкт-петербург': 'spb', 'саратов': 'saratov', 'энгельс': 'engels'}
# Known nearby settlements are distinct even if a broker also writes the nearest city.
_OTHER = {'приволжский', 'прибрежное', 'новопушкинское', 'генеральское', 'маркс', 'балаково', 'вольск', 'балашов'}
_CITY_PREFIX = re.compile(r'^(?:город\s+|г\s*\.\s*|г\s+)')
_SETTLEMENT_PREFIX = re.compile(
    r'^(?:поселок\s+|рабочий поселок\s+|пос\s*\.\s*|село\s+|с\s*\.\s*|деревня\s+|р\s*\.\s*п\s*\.\s*)'
)
_YANDEX_OFFER = re.compile(r'/offer/\d+/?\Z')


def _text(value):
    if not isinstance(value, str):
        return ''
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().replace('ё', 'е').split())


def _evidence(address):
    parties = set()
    for component in re.split(r'[,;\n]+', address if isinstance(address, str) else ''):
        item = _text(component).strip('«»" ')
        city = _CITY.get(_CITY_PREFIX.sub('', item))
        if city:
            parties.add(city)
        elif item in _OTHER or _CITY_PREFIX.match(item) or _SETTLEMENT_PREFIX.match(item):
            parties.add('other')
    return parties


def confirmed_address_city(address, *, source_locality=None):
    """Return a recognized, unambiguous exact locality; never infer it from prose."""
    parties = _evidence(address)
    if locality := _text(source_locality):
        # `addressLocality` is a locality rather than a description: other or
        # ambiguous content there must not silently override contrary evidence.
        parties.add(_CITY.get(_CITY_PREFIX.sub('', locality), 'other'))
    if len(parties) == 1:
        city = next(iter(parties))
        if city != 'other':
            return city
    return None


def _url(value):
    try:
        result = urlsplit(value) if isinstance(value, str) else None
        if result is not None and result.scheme == 'https':
            return result
    except ValueError:
        pass
    return None


def conflicts_with_saratov(address, url=None):
    """Quarantine new, explicitly Engels listings instead of storing them as Saratov."""
    if 'engels' in _evidence(address):
        return True
    loc = _url(url)
    return bool(loc and loc.netloc in {'www.avito.ru', 'avito.ru', 'm.avito.ru'} and loc.path.startswith('/engels/'))


def can_collect_engels(source, url, address, *, source_locality=None, inside_verified_boundary=False):
    """Contract for a future explicitly enabled source, not a way to enable collection."""
    loc = _url(url)
    return bool(inside_verified_boundary is True and source == 'yandex' and loc
                and loc.netloc == 'realty.yandex.ru' and _YANDEX_OFFER.fullmatch(loc.path)
                and confirmed_address_city(address, source_locality=source_locality) == 'engels')


def engels_keys(raw: Path) -> set[tuple[str, str]]:
    """Also exclude conflicts known only from the merged archive or approved feed."""
    keys = set()
    archive = raw / "engels" / "exclusions.jsonl"
    if archive.is_file():
        with archive.open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                keys.add((str(row["source"]).strip().lower(), str(row["offer_id"]).strip()))
    routed = raw.parent / "engels-feed" / "routing.sqlite3"
    if routed.is_file():
        import sqlite3
        with closing(sqlite3.connect(routed.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            keys.update(db.execute("SELECT DISTINCT source,offer_id FROM captures"))
    state = raw.parent / "engels-feed" / "engels-intake"
    if (state / "engels-intake.sqlite3").is_file():
        from pipeline.engels_live.intake import connect, guard_store
        with closing(connect(guard_store(state), read_only=True)) as db:
            keys.update(("yandex", row["offer_id"]) for row in db.execute("SELECT offer_id FROM offers"))
    return keys
