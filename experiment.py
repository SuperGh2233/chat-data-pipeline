"""在同一批合成数据上，对比 5 种去重策略在 5 个场景下的结果。

用法：python3 experiment.py
输出：终端打印 Markdown 表格，并写入 results/results.json 和 results/results.md
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import gen_data
import pipeline

SCENARIOS = [
    ("同一文件跑两次", ["pc_day1", "pc_day1"]),
    ("增量导出有重叠，含迟到消息", ["pc_day1", "pc_day2"]),
    ("换设备重新导出", ["pc_day2", "phone_full"]),
    ("上游改了一条消息", ["pc_day2", "pc_day2_edited"]),
    ("同一秒两条相同消息", ["pc_day2"]),
]

LABELS = {
    "naive": "直接插入",
    "source_key": "来源+编号",
    "watermark": "来源+编号+水位",
    "content_key": "内容键",
    "content_key_seq": "内容键+序号",
}


def evaluate(conn, files: list[Path], truth: dict) -> dict:
    expected = {m["_truth_id"] for f in files for m in pipeline.read_jsonl(f)}
    rows = conn.execute("SELECT COUNT(*) FROM raw_messages").fetchone()[0]
    covered = {r[0] for r in conn.execute("SELECT DISTINCT truth_id FROM raw_messages")}
    result = {
        "expected": len(expected),
        "rows": rows,
        "duplicates": rows - len(covered),
        "missing": len(expected - covered),
    }
    texts = [r[0] for r in conn.execute(
        "SELECT text FROM raw_messages WHERE truth_id = ? ORDER BY id", (truth["edited_id"],))]
    result["edited_texts"] = texts
    return result


def run(data_dir: Path) -> list[dict]:
    truth = json.loads((data_dir / "truth.json").read_text(encoding="utf-8"))
    results = []
    for scenario, names in SCENARIOS:
        files = [data_dir / f"{n}.jsonl" for n in names]
        for strategy in pipeline.STRATEGIES:
            conn = pipeline.connect(":memory:")
            steps = [pipeline.ingest(conn, f, strategy) for f in files]
            r = evaluate(conn, files, truth)
            r.update(scenario=scenario, strategy=strategy, steps=steps)
            if scenario == "上游改了一条消息":
                r["edit_outcome"] = (
                    "只有新文本" if r["edited_texts"] == [truth["edited_new_text"]] else
                    "只有旧文本" if r["edited_texts"] == [truth["edited_old_text"]] else
                    "新旧各一行" if sorted(r["edited_texts"]) == sorted(
                        [truth["edited_old_text"], truth["edited_new_text"]]) else
                    f"{len(r['edited_texts'])} 行")
            results.append(r)
            conn.close()
    return results


def to_markdown(results: list[dict], truth: dict) -> str:
    lines = [
        f"数据：合成 {truth['total_messages']} 条消息（随机种子 {truth['seed']}），"
        f"其中 {len(truth['late_sync_ids'])} 条第一次导出时未同步，"
        f"{len(truth['same_second_duplicates'])} 组同一秒相同消息。",
        "",
        "| 场景 | 应有条数 | " + " | ".join(LABELS[s] for s in pipeline.STRATEGIES) + " |",
        "|---|---|" + "---|" * len(pipeline.STRATEGIES),
    ]
    for scenario, _ in SCENARIOS:
        row = [r for r in results if r["scenario"] == scenario]
        cells = []
        for r in row:
            cell = f"重复 {r['duplicates']} / 丢失 {r['missing']}"
            if "edit_outcome" in r:
                cell += f"（{r['edit_outcome']}）"
            cells.append(cell)
        lines.append(f"| {scenario} | {row[0]['expected']} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


if __name__ == "__main__":
    root = Path(__file__).parent
    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp)
        truth = gen_data.generate(data_dir)
        results = run(data_dir)
    out = root / "results"
    out.mkdir(exist_ok=True)
    (out / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    md = to_markdown(results, truth)
    (out / "results.md").write_text(md + "\n", encoding="utf-8")
    print(md)
