"""Non-destructive projection of listing evidence. Never infer activity from a failed check."""
from functools import lru_cache
import math
import re
from datetime import datetime, timedelta, timezone

from ml_service.price_features import CITY_OUTLIER_BOUNDS
from parser.schema import describes_fractional_sale, describes_room_sale

VERSION = 'quality-2'
TTL = timedelta(hours=24)
FIELDS = {'title', 'description', 'sale_method', 'is_share', 'address'}
AUCTION = re.compile(r'\b(?:через торги|с торгов|на торгах|на аукционе?|аукцион|торги по банкротству)\b')
SHARE = re.compile(r'(?:^|\b(?:продам|прода[её]тся|в продаже|продаю)\s+)(?:\d+\s*/\s*\d+\s+)?дол[яюи]\b')
ROOM = re.compile(r'^комнат[ау]\b(?:\s+\d|\s+в\s+(?:общежит|коммунал)|$)')
LOCALITIES = {'москва':'moscow','санкт-петербург':'spb','саратов':'saratov','энгельс':'engels',
              'дубна':'other','балашиха':'other','мурино':'other','кудрово':'other'}


def locality_conflict(city, address):
    parts = re.split('[,;]', str(address or '').casefold())
    names = (re.sub(r'^(?:г\.\s*|город\s+)', '', p.strip()) for p in parts)
    return any(name in LOCALITIES and LOCALITIES[name] != city for name in names)


def kind(row):
    if str(row.get('is_share')).strip().lower() in {'true','yes','1','1.0','да'}:
        return 'share'
    for field in ('title','sale_method','description'):
        text = str(row.get(field) or '').strip().lower()
        if not text:
            continue
        if 'дол' in text and (SHARE.search(text) or describes_fractional_sale(text)):
            return 'share'
        if 'комнат' in text and (ROOM.match(text) or describes_room_sale(text)):
            return 'room'
        if ('торг' in text or 'аукцион' in text) and (AUCTION.search(text) or text == 'торги'):
            return 'auction'
    return None


@lru_cache(maxsize=3)
def district_index(city):
    # Same immutable release asset as the map. Load only after API initialization.
    from .market_districts import boundaries
    return boundaries(city)


def outside_scope(city, latitude, longitude):
    if city not in CITY_OUTLIER_BOUNDS or latitude in (None, '') or longitude in (None, ''):
        return False  # Missing points do not establish geography.
    try:
        x, y = float(longitude), float(latitude)
    except (ValueError, TypeError):
        return True
    return (not math.isfinite(x) or not math.isfinite(y)
            or district_index(city).locate(x, y) is None)


def failed_check(row):
    return bool(row.get('error')) or str(row.get('success')).strip().lower() in {'false','0','no'}


def static_reason(city, row):
    if locality_conflict(city, row.get('address')):
        return 'locality'
    if outside_scope(city, row.get('latitude'), row.get('longitude')):
        return 'unresolved_district'
    return kind(row)


def review_reason(city, row, price, area):
    category = row.get('_scope_result') or static_reason(city,row)
    if category == 'ok':
        category = None
    if category:
        return category
    if price is None or area is None:
        return 'missing'
    if not (math.isfinite(price) and math.isfinite(area) and price > 0 and area > 0):
        return 'invalid'
    bounds = CITY_OUTLIER_BOUNDS.get(city)
    if bounds:
        for field, value in (('area',area), ('price',price), ('ppm2',price/area)):
            if not bounds['min_'+field] <= value <= bounds['max_'+field]:
                return field
    return None


def availability(state, checked, now=None):
    if state == 'withdrawn':
        return 'withdrawn'
    if state != 'observed' or not checked:
        return 'unchecked'
    try:
        stamp = datetime.fromisoformat(checked) if isinstance(checked, str) else checked
    except ValueError:
        return 'unchecked'
    if not isinstance(stamp, datetime):
        return 'unchecked'
    now = now or datetime.now(timezone.utc)
    if not stamp.tzinfo or stamp > now:
        return 'unchecked'
    return 'active' if now - stamp <= TTL else 'stale'
