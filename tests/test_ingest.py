import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import gen_data  # noqa: E402
import pipeline  # noqa: E402


class IngestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.data = Path(cls._tmp.name)
        cls.truth = gen_data.generate(cls.data)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _load(self, strategy, *names):
        conn = pipeline.connect(":memory:")
        for n in names:
            pipeline.ingest(conn, self.data / f"{n}.jsonl", strategy)
        return conn

    def _count(self, conn, sql="SELECT COUNT(*) FROM raw_messages", args=()):
        return conn.execute(sql, args).fetchone()[0]

    def test_generator_is_deterministic(self):
        with tempfile.TemporaryDirectory() as other:
            again = gen_data.generate(Path(other))
            self.assertEqual(again, self.truth)
            self.assertEqual((Path(other) / "pc_day2.jsonl").read_bytes(),
                             (self.data / "pc_day2.jsonl").read_bytes())

    def test_naive_rerun_duplicates_every_row(self):
        conn = self._load("naive", "pc_day1", "pc_day1")
        self.assertEqual(self._count(conn), 2 * self.truth["day1_messages"])

    def test_source_key_rerun_is_idempotent(self):
        conn = self._load("source_key", "pc_day1")
        before = self._count(conn)
        stats = pipeline.ingest(conn, self.data / "pc_day1.jsonl", "source_key")
        self.assertEqual(stats["inserted"], 0)
        self.assertEqual(self._count(conn), before)

    def test_source_key_duplicates_on_reexport_from_other_device(self):
        conn = self._load("source_key", "pc_day2", "phone_full")
        self.assertEqual(self._count(conn), 2 * self.truth["total_messages"])

    def test_source_key_keeps_stale_text_after_edit(self):
        conn = self._load("source_key", "pc_day2", "pc_day2_edited")
        texts = [r[0] for r in conn.execute(
            "SELECT text FROM raw_messages WHERE truth_id = ?", (self.truth["edited_id"],))]
        self.assertEqual(texts, [self.truth["edited_old_text"]])

    def test_watermark_drops_late_synced_messages(self):
        conn = self._load("watermark", "pc_day1", "pc_day2")
        covered = {r[0] for r in conn.execute("SELECT truth_id FROM raw_messages")}
        self.assertEqual(set(self.truth["late_sync_ids"]) - covered, set(self.truth["late_sync_ids"]))

    def test_content_key_merges_same_second_duplicates(self):
        conn = self._load("content_key", "pc_day2")
        lost = self.truth["total_messages"] - self._count(conn)
        self.assertEqual(lost, len(self.truth["same_second_duplicates"]))

    def test_content_key_seq_keeps_duplicates_and_survives_reexport(self):
        conn = self._load("content_key_seq", "pc_day2", "phone_full")
        self.assertEqual(self._count(conn), self.truth["total_messages"])
        self.assertEqual(self._count(conn, "SELECT COUNT(DISTINCT truth_id) FROM raw_messages"),
                         self.truth["total_messages"])

    def test_ingest_is_atomic_on_bad_row(self):
        bad = self.data / "bad.jsonl"
        rows = pipeline.read_jsonl(self.data / "pc_day1.jsonl")[:3]
        del rows[2]["ts"]
        bad.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
        conn = pipeline.connect(":memory:")
        with self.assertRaises(KeyError):
            pipeline.ingest(conn, bad, "source_key")
        self.assertEqual(self._count(conn), 0)


if __name__ == "__main__":
    unittest.main()
