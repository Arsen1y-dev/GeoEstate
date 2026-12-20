import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from pipeline.engels_archive.stage_history import stage


class HistoryTest(unittest.TestCase):
    def test_overlap_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            db = folder / "history.db"
            record = {
                "city": "engels",
                "source": "yandex",
                "offer_id": "42",
                "price": 100,
            }
            for name in ("details", "actuality_state", "price_history"):
                (folder / (name + ".jsonl")).write_text(json.dumps(record))
            initial = stage(db, folder, "local")
            self.assertEqual(stage(db, folder, "server"), initial)
            self.assertEqual(stage(db, folder, "server"), initial)
            (folder / "details.jsonl").write_text(json.dumps(dict(record, price=110)))
            (folder / "price_history.jsonl").write_text(
                json.dumps(dict(record, city="saratov"))
            )
            with self.assertRaises(ValueError):
                stage(db, folder, "server")
            conn = sqlite3.connect(db)
            try:
                self.assertEqual(
                    conn.execute(
                        "SELECT count(*),sum(from_local),sum(from_server) FROM archive_events"
                    ).fetchone(),
                    (3, 3, 3),
                )
            finally:
                conn.close()
