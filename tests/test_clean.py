import json
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import build  # noqa: E402
import clean  # noqa: E402
import gen_data  # noqa: E402
import pipeline  # noqa: E402


def msg(conv, sender, ts, text, msg_id=None, source="pc"):
    return {"conv_id": conv, "sender": sender, "ts": ts, "text": text,
            "source": source, "msg_id": msg_id if msg_id is not None else ts, "id": ts}


class MaskTest(unittest.TestCase):
    def test_masks_phone_id_email_price(self):
        counts = Counter()
        out = clean.mask("电话13812345678，身份证11010519900307123X，邮箱a.b@example.com，学费4999元", counts)
        self.assertEqual(out, "电话[手机号]，身份证[身份证号]，邮箱[邮箱]，学费[价格]")
        self.assertEqual(counts, Counter({"手机号": 1, "身份证号": 1, "邮箱": 1, "价格": 1}))

    def test_keeps_numbers_that_are_not_sensitive(self):
        text = "可以分 12 期，晚上 8 点直播，开课 7 天内可以退款"
        self.assertEqual(clean.mask(text), text)

    def test_does_not_mask_part_of_longer_number(self):
        self.assertEqual(clean.mask("订单号 213812345678901"), "订单号 213812345678901")

    def test_price_with_space_and_decimal(self):
        self.assertEqual(clean.mask("每期 416.58 元"), "每期 [价格]")


class ConversationTest(unittest.TestCase):
    def test_merges_consecutive_and_trims_edges(self):
        stats = Counter()
        convs = clean.build_conversations([
            msg("c1", "agent", 1, "您好"),
            msg("c1", "customer", 2, "多少钱"),
            msg("c1", "customer", 3, "能分期吗"),
            msg("c1", "agent", 4, "可以"),
            msg("c1", "customer", 5, "好的"),
        ], stats)
        self.assertEqual(convs, [{"id": "c1", "conversations": [
            {"from": "human", "value": "多少钱\n能分期吗"},
            {"from": "gpt", "value": "可以"},
        ]}])
        self.assertEqual(stats["合并进上一轮的消息"], 1)
        self.assertEqual(stats["去掉的开头客服轮"], 1)
        self.assertEqual(stats["去掉的结尾客户轮"], 1)

    def test_drops_conversation_without_reply(self):
        stats = Counter()
        self.assertEqual(clean.build_conversations([msg("c2", "customer", 1, "在吗")], stats), [])
        self.assertEqual(stats["丢弃的会话：不足一问一答"], 1)


class LatestVersionTest(unittest.TestCase):
    def test_edited_message_keeps_only_new_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            truth = gen_data.generate(data)
            conn = pipeline.connect(":memory:")
            for name in ("pc_day2", "pc_day2_edited"):
                pipeline.ingest(conn, data / f"{name}.jsonl", "content_key_seq")
            raw = conn.execute("SELECT COUNT(*) FROM raw_messages WHERE truth_id = ?",
                               (truth["edited_id"],)).fetchone()[0]
            self.assertEqual(raw, 2, "原始层应保留新旧两版")
            latest = clean.latest_versions(conn)
            self.assertEqual(len(latest), truth["total_messages"])
            edited_ids = {r[0] for r in conn.execute(
                "SELECT id FROM raw_messages WHERE truth_id = ?", (truth["edited_id"],))}
            texts = [m["text"] for m in latest if m["id"] in edited_ids]
            self.assertEqual(texts, [truth["edited_new_text"]])


class EndToEndTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_export_has_no_leaks_and_valid_turn_order(self):
        report = build.build(self.root)
        audit = report["clean"]["audit"]
        self.assertEqual(audit["bad_turn_order"], 0)
        self.assertEqual(sum(audit["leaks"].values()), 0)
        self.assertGreater(report["clean"]["masked"].get("手机号", 0), 0)
        self.assertGreater(report["clean"]["masked"].get("价格", 0), 0)
        truth = json.loads((self.root / "data" / "truth.json").read_text(encoding="utf-8"))
        self.assertEqual(report["clean"]["after_latest_version"], truth["total_messages"])

    def test_rebuild_is_byte_identical(self):
        first = build.build(self.root)["output_sha256"]
        second = build.build(self.root)["output_sha256"]
        self.assertEqual(first, second)

    def test_export_is_valid_sharegpt(self):
        build.build(self.root)
        data = json.loads((self.root / "out" / "train.sharegpt.json").read_text(encoding="utf-8"))
        self.assertTrue(data)
        for item in data:
            self.assertEqual(set(item), {"id", "conversations"})
            for turn in item["conversations"]:
                self.assertEqual(set(turn), {"from", "value"})
                self.assertIn(turn["from"], ("human", "gpt"))
                self.assertTrue(turn["value"].strip())


if __name__ == "__main__":
    unittest.main()
