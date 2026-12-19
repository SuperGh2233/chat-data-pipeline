"""生成合成的课程咨询聊天导出文件，用来做入库实验。

数据全部由随机种子生成，不含任何真实聊天记录。每条消息带一个 _truth_id，
只给实验评估用：真实的聊天导出里没有这个字段，管道也不会读它。

生成的文件（模拟同一批聊天被导出多次的几种情况）：
  pc_day1.jsonl         电脑端第一次导出，少了几条当时还没同步过来的消息
  pc_day2.jsonl         电脑端第二次导出，包含全部消息，消息编号和第一次一致
  phone_full.jsonl      手机端导出同一批消息，消息编号是手机自己的
  pc_day2_edited.jsonl  和 pc_day2 相同，但有一条消息的内容被修改过
  truth.json            评估用的标准答案
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

SEED = 42
CONVERSATIONS = 40
LATE_SYNC = 5          # 第一次导出时还没同步过来的消息条数
BASE_TS = 1793462400   # 2026-11-01 00:00:00 +08:00

CUSTOMER = [
    "这个课多少钱？",
    "有没有分期？",
    "我是零基础，可以学吗？",
    "我电话是{phone}，方便的话打给我",
    "上课时间是晚上吗？",
    "报名后能退款吗？",
    "我再考虑一下",
]
AGENT = [
    "课程价格是{price}元，本周报名有优惠",
    "可以分 12 期，每期{inst}元",
    "零基础可以的，前两周从 Python 讲起",
    "晚上 8 点直播，有回放",
    "开课 7 天内可以全额退款",
    "好的，稍后联系您",
]


def _fake_phone(rng: random.Random) -> str:
    return "1" + rng.choice("3579") + "".join(str(rng.randint(0, 9)) for _ in range(9))


def _fill(template: str, rng: random.Random) -> str:
    price = rng.choice([3999, 4999, 5999])
    return template.format(phone=_fake_phone(rng), price=price, inst=round(price / 12))


def build_messages(rng: random.Random) -> list[dict]:
    messages = []
    double_ok_convs = set(rng.sample(range(CONVERSATIONS), 3))
    for c in range(CONVERSATIONS):
        conv_id = f"c{c:03d}"
        ts = BASE_TS + c * 5 * 3600
        n = rng.randint(6, 12)
        conv_msgs = []
        for i in range(n):
            sender = "customer" if i % 2 == 0 else "agent"
            pool = CUSTOMER if sender == "customer" else AGENT
            ts += rng.randint(20, 600)
            conv_msgs.append({"conv_id": conv_id, "sender": sender, "ts": ts,
                              "text": _fill(rng.choice(pool), rng)})
        if c in double_ok_convs:
            # 客户在同一秒连发两条「好的」：这是两条真实存在的消息
            ts += rng.randint(20, 600)
            for _ in range(2):
                conv_msgs.append({"conv_id": conv_id, "sender": "customer", "ts": ts, "text": "好的"})
        for idx, m in enumerate(conv_msgs):
            m["_truth_id"] = f"{conv_id}-{idx:02d}"
        messages.extend(conv_msgs)
    return messages


def _write(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def generate(out_dir: Path) -> dict:
    rng = random.Random(SEED)
    out_dir.mkdir(parents=True, exist_ok=True)
    messages = build_messages(rng)

    # 电脑端：按时间顺序编号；手机端：按会话顺序编号，编号范围也不同
    pc_order = sorted(messages, key=lambda m: (m["ts"], m["conv_id"], m["_truth_id"]))
    pc_id = {m["_truth_id"]: i + 1 for i, m in enumerate(pc_order)}
    phone_id = {m["_truth_id"]: 900001 + i for i, m in enumerate(messages)}

    def as_export(rows, source, ids):
        return [dict(source=source, msg_id=ids[m["_truth_id"]], **m) for m in rows]

    ts_sorted = sorted(m["ts"] for m in messages)
    cutoff = ts_sorted[int(len(ts_sorted) * 0.7)]
    before_cutoff = [m for m in pc_order if m["ts"] <= cutoff]
    # 迟到消息的时间都早于第一次导出里最晚的消息，水位会把它们挡在外面
    late = rng.sample([m for m in before_cutoff if m["ts"] < cutoff], LATE_SYNC)
    late_ids = {m["_truth_id"] for m in late}
    day1 = [m for m in before_cutoff if m["_truth_id"] not in late_ids]

    edited = next(m for m in pc_order if m["text"].startswith("课程价格是"))
    new_text = "课程价格是4599元，今天报名再减 200"
    edited_rows = [dict(m, text=new_text) if m is edited else m for m in pc_order]

    _write(out_dir / "pc_day1.jsonl", as_export(day1, "pc", pc_id))
    _write(out_dir / "pc_day2.jsonl", as_export(pc_order, "pc", pc_id))
    _write(out_dir / "phone_full.jsonl", as_export(messages, "phone", phone_id))
    _write(out_dir / "pc_day2_edited.jsonl", as_export(edited_rows, "pc", pc_id))

    dup_pairs = []
    by_key: dict = {}
    for m in messages:
        by_key.setdefault((m["conv_id"], m["sender"], m["ts"], m["text"]), []).append(m["_truth_id"])
    dup_pairs = [ids for ids in by_key.values() if len(ids) > 1]

    truth = {
        "seed": SEED,
        "total_messages": len(messages),
        "day1_messages": len(day1),
        "late_sync_ids": sorted(late_ids),
        "watermark_cutoff_ts": cutoff,
        "edited_id": edited["_truth_id"],
        "edited_old_text": edited["text"],
        "edited_new_text": new_text,
        "same_second_duplicates": dup_pairs,
    }
    (out_dir / "truth.json").write_text(json.dumps(truth, ensure_ascii=False, indent=2), encoding="utf-8")
    return truth


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "data"
    t = generate(target)
    print(f"写入 {target}：共 {t['total_messages']} 条消息，第一次导出 {t['day1_messages']} 条，"
          f"同一秒重复 {len(t['same_second_duplicates'])} 组")
