import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from parser.city_scope import engels_keys
from .routing import route


class RoutingTest(TestCase):
    def test_replay_append_and_conflicting_address(self):
        with TemporaryDirectory() as tmp, patch('pipeline.engels_live.routing._registry') as reg:
            root = Path(tmp).resolve()
            feed, raw = root/'engels-feed', root/'raw'
            feed.mkdir(mode=0o700)
            (feed/'routing.sha256').write_text('0'*64)
            (raw/'engels').mkdir(parents=True)
            (raw/'engels/exclusions.jsonl').touch()
            city = raw/'batches/b1/saratov'
            city.mkdir(parents=True)
            out = city/'details_out_of_region.jsonl'
            dt = datetime.now(timezone.utc)
            r = dict(address='Энгельс, Овражная улица, 40', source='yandex',offer_id='123',
                     url='https://realty.yandex.ru/offer/123/',price=3000000,parsed_at=dt.isoformat())
            reg.return_value.lookup.return_value = None
            out.write_text(json.dumps(r)+'\n')
            self.assertEqual(route(feed,raw,dt)['added_events'],1)
            self.assertEqual(route(feed,raw,dt)['files_read'],0)
            with out.open('a') as f:
                for record in [r,dict(r,price=3010000),dict(r,offer_id='345'),
                               dict(r,address='Саратов, улица Энгельса, 2')]:
                    print(json.dumps(record),file=f)
            stats = route(feed,raw,dt)
            self.assertEqual((stats['added_events'],stats['routed'],stats['routed_gar']),(1,1,0))
            self.assertEqual(engels_keys(raw),{('yandex','123')})
