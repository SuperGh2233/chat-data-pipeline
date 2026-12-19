"""清洗层：从原始层取数据，整理成可以直接训练的多轮对话。

步骤：
  1. latest_versions   同一条消息（来源 + 编号相同）有多个版本时，只取最后入库的那一版
  2. mask              把手机号、身份证号、邮箱、价格换成占位符
  3. build_conversations  按会话合并：连续同一发送者的消息合成一轮，
                          去掉开头的客服消息和结尾没有回复的客户消息
  4. export_sharegpt   写出 ShareGPT 格式（LLaMA-Factory 等框架可直接读取）
  5. audit             重新扫描导出文件，确认没有残留的敏感信息

原始层不做任何修改，清洗层每次都从原始层完整重算，所以同样的原始数据总是得到同样的输出。
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

# 顺序有意义：身份证号要先于手机号替换，否则 18 位号码里的 11 位会先被当成手机号
PATTERNS = [
    ("身份证号", re.compile(r"(?<![0-9])[1-9][0-9]{16}[0-9Xx](?![0-9])")),
    ("手机号", re.compile(r"(?<![0-9])1[3-9][0-9]{9}(?![0-9])")),
    ("邮箱", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    # 只替换带「元」的金额，「12 期」「8 点」「7 天」这类数字保留
    ("价格", re.compile(r"(?<![0-9.])[0-9]+(?:\.[0-9]{1,2})?\s*元")),
]

ROLE = {"customer": "human", "agent": "gpt"}


def latest_versions(conn: sqlite3.Connection) -> list[dict]:
    """每个「来源 + 编号」只取 id 最大（最后入库）的一行，按会话和时间排序。"""
    rows = conn.execute(
        """
        SELECT r.id, r.source, r.msg_id, r.conv_id, r.sender, r.ts, r.text
        FROM raw_messages r
        JOIN (SELECT MAX(id) AS id FROM raw_messages GROUP BY source, msg_id) latest
          ON latest.id = r.id
        ORDER BY r.conv_id, r.ts, r.id
        """
    ).fetchall()
    keys = ("id", "source", "msg_id", "conv_id", "sender", "ts", "text")
    return [dict(zip(keys, r)) for r in rows]


def mask(text: str, counts: Counter | None = None) -> str:
    for name, pattern in PATTERNS:
        text, n = pattern.subn(f"[{name}]", text)
        if counts is not None and n:
            counts[name] += n
    return text


def build_conversations(messages: list[dict], stats: Counter | None = None) -> list[dict]:
    stats = stats if stats is not None else Counter()
    by_conv: dict[str, list[dict]] = {}
    for m in messages:
        by_conv.setdefault(m["conv_id"], []).append(m)

    conversations = []
    for conv_id in sorted(by_conv):
        turns: list[dict] = []
        for m in by_conv[conv_id]:
            role = ROLE[m["sender"]]
            if turns and turns[-1]["from"] == role:
                turns[-1]["value"] += "\n" + m["text"]
                stats["合并进上一轮的消息"] += 1
            else:
                turns.append({"from": role, "value": m["text"]})
        while turns and turns[0]["from"] != "human":
            turns.pop(0)
            stats["去掉的开头客服轮"] += 1
        while turns and turns[-1]["from"] != "gpt":
            turns.pop()
            stats["去掉的结尾客户轮"] += 1
        if len(turns) < 2:
            stats["丢弃的会话：不足一问一答"] += 1
            continue
        conversations.append({"id": conv_id, "conversations": turns})
    return conversations


def export_sharegpt(conversations: list[dict], path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(conversations, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def audit(path: str | Path) -> dict:
    """扫描导出文件里的所有对话内容，统计每类敏感信息的残留条数。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    leaks: Counter = Counter()
    bad_order = 0
    for item in data:
        roles = [t["from"] for t in item["conversations"]]
        if roles[0] != "human" or roles[-1] != "gpt" or any(a == b for a, b in zip(roles, roles[1:])):
            bad_order += 1
        for t in item["conversations"]:
            for name, pattern in PATTERNS:
                leaks[name] += len(pattern.findall(t["value"]))
    return {"conversations": len(data), "bad_turn_order": bad_order,
            "leaks": {name: leaks[name] for name, _ in PATTERNS}}


def run(conn: sqlite3.Connection, out_path: str | Path) -> dict:
    raw_rows = conn.execute("SELECT COUNT(*) FROM raw_messages").fetchone()[0]
    messages = latest_versions(conn)
    masked: Counter = Counter()
    for m in messages:
        m["text"] = mask(m["text"], masked)
    stats: Counter = Counter()
    conversations = build_conversations(messages, stats)
    export_sharegpt(conversations, out_path)
    return {
        "raw_rows": raw_rows,
        "after_latest_version": len(messages),
        "masked": dict(masked),
        "structure": dict(stats),
        "conversations": len(conversations),
        "turns": sum(len(c["conversations"]) for c in conversations),
        "audit": audit(out_path),
    }
