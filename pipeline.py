"""对话数据管道的原始层：把聊天导出文件写进 SQLite。

同一份入库代码支持 5 种去重策略，方便在同样的数据上对比：

  naive            直接插入，不去重
  source_key       按「来源 + 来源里的消息编号」去重（和课程仓库 ai-sale-course 的做法一样）
  watermark        source_key 之外，再只收时间晚于上次最大时间的消息（增量水位）
  content_key      按「会话 + 发送者 + 时间 + 内容哈希」去重，不依赖消息编号
  content_key_seq  content_key 再加「本文件里第几次出现」，区分同一秒发的两条相同消息
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from pathlib import Path

STRATEGIES = ("naive", "source_key", "watermark", "content_key", "content_key_seq")

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_messages (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    source    TEXT    NOT NULL,
    msg_id    INTEGER NOT NULL,
    conv_id   TEXT    NOT NULL,
    sender    TEXT    NOT NULL,
    ts        INTEGER NOT NULL,
    text      TEXT    NOT NULL,
    dedup_key TEXT,             -- naive 策略下为空，SQLite 唯一索引允许多个空值
    truth_id  TEXT              -- 只给实验评估用，入库逻辑不读它
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_raw_dedup ON raw_messages(dedup_key);
CREATE TABLE IF NOT EXISTS ingest_state (
    source TEXT PRIMARY KEY,
    max_ts INTEGER NOT NULL
);
"""


def connect(path: str | Path = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.executescript(SCHEMA)
    return conn


def read_jsonl(path: str | Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _content_key(m: dict) -> str:
    digest = hashlib.sha1(m["text"].encode("utf-8")).hexdigest()[:16]
    return f"c:{m['conv_id']}:{m['sender']}:{m['ts']}:{digest}"


def dedup_key(m: dict, strategy: str, seen: Counter) -> str | None:
    if strategy == "naive":
        return None
    if strategy in ("source_key", "watermark"):
        return f"s:{m['source']}:{m['msg_id']}"
    key = _content_key(m)
    if strategy == "content_key":
        return key
    if strategy == "content_key_seq":
        seen[key] += 1
        return f"{key}:{seen[key]}"
    raise ValueError(f"未知策略：{strategy}")


def ingest(conn: sqlite3.Connection, path: str | Path, strategy: str) -> dict:
    """把一个导出文件写进原始层，整个文件在一个事务里完成。"""
    if strategy not in STRATEGIES:
        raise ValueError(f"未知策略：{strategy}，可选 {STRATEGIES}")
    rows = read_jsonl(path)
    watermarks = dict(conn.execute("SELECT source, max_ts FROM ingest_state").fetchall())
    seen: Counter = Counter()
    inserted = skipped_by_watermark = 0
    file_max: dict[str, int] = {}

    with conn:
        for m in rows:
            file_max[m["source"]] = max(file_max.get(m["source"], 0), m["ts"])
            if strategy == "watermark" and m["ts"] <= watermarks.get(m["source"], -1):
                skipped_by_watermark += 1
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO raw_messages"
                " (source, msg_id, conv_id, sender, ts, text, dedup_key, truth_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (m["source"], m["msg_id"], m["conv_id"], m["sender"], m["ts"], m["text"],
                 dedup_key(m, strategy, seen), m.get("_truth_id")),
            )
            inserted += cur.rowcount
        if strategy == "watermark":
            for source, ts in file_max.items():
                conn.execute(
                    "INSERT INTO ingest_state (source, max_ts) VALUES (?, ?)"
                    " ON CONFLICT(source) DO UPDATE SET max_ts = MAX(max_ts, excluded.max_ts)",
                    (source, ts),
                )

    return {"read": len(rows), "inserted": inserted,
            "ignored": len(rows) - inserted - skipped_by_watermark,
            "skipped_by_watermark": skipped_by_watermark}
