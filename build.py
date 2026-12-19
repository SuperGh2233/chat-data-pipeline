"""端到端：生成合成数据 → 入库原始层 → 清洗 → 导出 ShareGPT。

用法：python3 build.py
输出：out/train.sharegpt.json 和 out/build_report.json
入库顺序模拟真实情况：电脑端导出、手机端又导一次、电脑端再导出一份改过一条消息的版本。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import clean
import gen_data
import pipeline

STRATEGY = "content_key_seq"
INGEST_ORDER = ["pc_day1", "pc_day2", "phone_full", "pc_day2_edited"]


def build(root: Path) -> dict:
    data_dir = root / "data"
    out_dir = root / "out"
    gen_data.generate(data_dir)
    db_path = out_dir / "raw.db"
    out_dir.mkdir(exist_ok=True)
    if db_path.exists():
        db_path.unlink()  # 演示用：每次从空库重建，保证结果可复现
    conn = pipeline.connect(db_path)
    ingest = {name: pipeline.ingest(conn, data_dir / f"{name}.jsonl", STRATEGY) for name in INGEST_ORDER}
    out_path = out_dir / "train.sharegpt.json"
    report = {"strategy": STRATEGY, "ingest": ingest, "clean": clean.run(conn, out_path)}
    conn.close()
    report["output_sha256"] = hashlib.sha256(out_path.read_bytes()).hexdigest()
    (out_dir / "build_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                               encoding="utf-8")
    return report


if __name__ == "__main__":
    r = build(Path(__file__).parent)
    c = r["clean"]
    print(f"原始层 {c['raw_rows']} 行 → 取最新版本后 {c['after_latest_version']} 条消息")
    print(f"脱敏：{c['masked']}")
    print(f"结构调整：{c['structure']}")
    print(f"导出 {c['conversations']} 个会话，共 {c['turns']} 轮")
    print(f"导出后复查：{c['audit']}")
    print(f"输出文件 sha256：{r['output_sha256'][:16]}…")
