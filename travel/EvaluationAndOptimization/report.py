# -*- coding: utf-8 -*-
"""把评估结果 CSV 渲染成离线 HTML 报告。

用法：
    python report.py                       # 自动取 results/ 下最近一次运行的 result.csv
    python report.py --result results/20261201_103612            # 也可以直接给运行目录
    python report.py --result results/20261201_103612/result.csv
    python report.py --result xxx.csv --out results/report.html

产物：同目录下 report_<时间戳>.html + 同名 .summary.json
特点：单文件、内联样式、不依赖网络，双击即可在浏览器查看。
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
RESULT_DIR = EVAL_DIR / "results"

METRICS = ["Faithfulness", "Answer Relevancy", "Context Precision", "Context Recall", "Answer Correctness"]
METRIC_ALIAS = {
    "Faithfulness": "忠实度",
    "Answer Relevancy": "答案相关性",
    "Context Precision": "上下文精确率",
    "Context Recall": "上下文召回率",
    "Answer Correctness": "答案正确性",
}


def _num(value: Any) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float("nan")
    return out if math.isfinite(out) else float("nan")


def _mean(values: list[float]) -> float | None:
    usable = [v for v in values if math.isfinite(v)]
    return sum(usable) / len(usable) if usable else None


def _fmt(value: float | None) -> str:
    return "—" if value is None else f"{value:.3f}"


def _color(value: float | None) -> str:
    """0~1 分数映射颜色：红→黄→绿。"""
    if value is None or not math.isfinite(value):
        return "#c7ccd6"
    if value >= 0.8:
        return "#1f9d61"
    if value >= 0.6:
        return "#8aa832"
    if value >= 0.4:
        return "#d99a20"
    return "#cf4b3f"


def load_rows(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for row in rows:
        for name in METRICS:
            row[name] = _num(row.get(name))
        row["latency_ms"] = int(row.get("latency_ms") or 0)
        try:
            row["contexts"] = json.loads(row.get("contexts") or "[]")
        except json.JSONDecodeError:
            row["contexts"] = []
    return rows


def bar_block(name: str, value: float | None) -> str:
    width = 0 if value is None else max(2, round(value * 100))
    return f"""
      <div class="bar-row">
        <span class="bar-label">{METRIC_ALIAS[name]}<em>{name}</em></span>
        <span class="bar-track"><span class="bar-fill" style="width:{width}%;background:{_color(value)}"></span></span>
        <span class="bar-value" style="color:{_color(value)}">{_fmt(value)}</span>
      </div>"""


def row_html(index: int, row: dict[str, Any]) -> str:
    cells = "".join(
        f'<td class="num" style="color:{_color(row[n])}">{_fmt(row[n])}</td>' for n in METRICS
    )
    contexts = row.get("contexts") or []
    context_html = "".join(
        f'<div class="ctx"><span class="ctx-no">#{i}</span><pre>{html.escape(str(c))}</pre></div>'
        for i, c in enumerate(contexts, 1)
    ) or '<p class="muted">本次没有召回上下文</p>'
    return f"""
    <tr>
      <td class="idx">{index}</td>
      <td class="q">
        <div class="q-text">{html.escape(str(row.get('question') or ''))}</div>
        <div class="q-meta">{html.escape(str(row.get('category') or '未分类'))} · {html.escape(str(row.get('source_doc') or '-'))}</div>
      </td>
      {cells}
      <td class="num muted">{row['latency_ms'] / 1000:.1f}s</td>
    </tr>
    <tr class="detail-row">
      <td colspan="{3 + len(METRICS)}">
        <details>
          <summary>查看答案 / 标准答案 / 上下文（{len(contexts)} 条）</summary>
          <div class="detail-body">
            <h4>模型答案</h4><pre class="answer">{html.escape(str(row.get('answer') or '（空）'))}</pre>
            <h4>标准答案</h4><pre class="answer gt">{html.escape(str(row.get('ground_truth') or ''))}</pre>
            <h4>召回上下文</h4>{context_html}
          </div>
        </details>
      </td>
    </tr>"""


def build_html(path: Path, rows: list[dict[str, Any]]) -> str:
    averages = {name: _mean([row[name] for row in rows]) for name in METRICS}
    cards = "".join(
        f"""
        <div class="card metric">
          <span class="metric-name">{METRIC_ALIAS[name]}</span>
          <span class="metric-value" style="color:{_color(averages[name])}">{_fmt(averages[name])}</span>
          <span class="metric-key">{name}</span>
        </div>"""
        for name in METRICS
    )
    bars = "".join(bar_block(name, averages[name]) for name in METRICS)

    categories: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        categories.setdefault(str(row.get("category") or "未分类"), []).append(row)
    cat_rows = "".join(
        "<tr><td>{}</td><td class='num'>{}</td>{}</tr>".format(
            html.escape(name),
            len(items),
            "".join(f'<td class="num" style="color:{_color(_mean([r[n] for r in items]))}">'
                    f'{_fmt(_mean([r[n] for r in items]))}</td>' for n in METRICS),
        )
        for name, items in categories.items()
    )

    fallback = sum(1 for r in rows if str(r.get("fallback")) in {"1", "True", "true"})
    empty = sum(1 for r in rows if not str(r.get("answer") or "").strip())
    avg_latency = sum(r["latency_ms"] for r in rows) / len(rows) / 1000 if rows else 0

    body_rows = "".join(row_html(i, row) for i, row in enumerate(rows, 1))
    header_cells = "".join(f"<th>{METRIC_ALIAS[n]}<em>{n}</em></th>" for n in METRICS)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>RAG 评估报告 · {path.stem}</title>
<style>
  :root {{ --ink:#1b2233; --muted:#6b7488; --line:#e5e8ef; --bg:#f6f7fb; --card:#fff; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--ink);
         font:14px/1.6 "Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; }}
  .wrap {{ max-width:1240px; margin:0 auto; padding:32px 24px 64px; }}
  h1 {{ font-size:22px; margin:0 0 6px; }}
  .meta {{ color:var(--muted); font-size:13px; margin-bottom:24px; }}
  .metrics {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:14px; margin-bottom:22px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:14px; padding:16px 18px; }}
  .metric {{ display:flex; flex-direction:column; gap:2px; }}
  .metric-name {{ font-size:13px; color:var(--muted); }}
  .metric-value {{ font-size:30px; font-weight:700; line-height:1.2; }}
  .metric-key {{ font-size:11px; color:#9aa3b5; }}
  .panel {{ background:var(--card); border:1px solid var(--line); border-radius:14px; padding:18px 20px; margin-bottom:22px; }}
  .panel h2 {{ font-size:15px; margin:0 0 14px; }}
  .bar-row {{ display:grid; grid-template-columns:190px 1fr 56px; align-items:center; gap:12px; margin-bottom:10px; }}
  .bar-label {{ font-size:13px; color:var(--muted); }}
  .bar-label em {{ display:block; font-size:10px; color:#a7aebd; font-style:normal; }}
  .bar-track {{ height:10px; background:#eef0f6; border-radius:999px; overflow:hidden; }}
  .bar-fill {{ display:block; height:100%; border-radius:999px; }}
  .bar-value {{ text-align:right; font-variant-numeric:tabular-nums; font-weight:600; }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); }}
  thead th {{ text-align:left; font-size:12px; color:var(--muted); font-weight:600;
             padding:10px 10px; border-bottom:1px solid var(--line); white-space:nowrap; }}
  thead th em {{ display:block; font-size:9px; color:#a7aebd; font-style:normal; font-weight:400; }}
  tbody td {{ padding:10px; border-bottom:1px solid #f0f2f7; vertical-align:top; }}
  td.num {{ font-variant-numeric:tabular-nums; font-weight:600; white-space:nowrap; }}
  td.idx {{ color:#a7aebd; width:32px; }}
  td.q {{ min-width:320px; }}
  .q-text {{ font-weight:600; }}
  .q-meta {{ font-size:11px; color:#9aa3b5; margin-top:2px; }}
  .detail-row td {{ background:#fbfcff; padding:0; border-bottom:1px solid var(--line); }}
  details summary {{ cursor:pointer; padding:8px 12px; color:#4b6bd6; font-size:12px; }}
  .detail-body {{ padding:4px 16px 16px; }}
  .detail-body h4 {{ margin:12px 0 6px; font-size:12px; color:var(--muted); }}
  pre {{ margin:0; white-space:pre-wrap; word-break:break-word; font-size:12.5px; line-height:1.65;
        background:#fff; border:1px solid var(--line); border-radius:10px; padding:10px 12px; }}
  pre.gt {{ background:#f7fbf8; border-color:#dcefe2; }}
  .ctx {{ margin-bottom:8px; }}
  .ctx-no {{ font-size:11px; color:#9aa3b5; }}
  .muted {{ color:var(--muted); }}
  .foot {{ margin-top:26px; color:#9aa3b5; font-size:12px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>旅游 RAG 评估报告（RAGAS v1）</h1>
  <p class="meta">
    结果文件：{html.escape(path.name)} · 样本 {len(rows)} 条 · 平均耗时 {avg_latency:.1f}s/题 ·
    兜底 {fallback} 条 · 空答案 {empty} 条 · 生成于 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
  </p>

  <div class="metrics">{cards}</div>

  <section class="panel">
    <h2>五项指标均值</h2>
    {bars}
  </section>

  <section class="panel">
    <h2>分类表现</h2>
    <table>
      <thead><tr><th>分类</th><th>样本</th>{header_cells}</tr></thead>
      <tbody>{cat_rows}</tbody>
    </table>
  </section>

  <section class="panel">
    <h2>逐题明细</h2>
    <table>
      <thead><tr><th>#</th><th>问题</th>{header_cells}<th>耗时</th></tr></thead>
      <tbody>{body_rows}</tbody>
    </table>
  </section>

  <p class="foot">由 EvaluationAndOptimization/report.py 生成 · 五项指标来自 ragas.evaluate()，单条失败记为 NaN。</p>
</div>
</body>
</html>"""


def latest_result() -> Path | None:
    """优先取最新时间戳目录里的 result.csv，其次兼容旧的 result_*.csv。"""
    if not RESULT_DIR.exists():
        return None
    runs = [d for d in RESULT_DIR.iterdir()
            if d.is_dir() and (d / "result.csv").exists()]
    if runs:
        return max(runs, key=lambda p: p.stat().st_mtime) / "result.csv"
    legacy = list(RESULT_DIR.glob("result_*.csv"))
    if legacy:
        return max(legacy, key=lambda p: p.stat().st_mtime)
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="把评估结果 CSV 渲染为 HTML 报告")
    parser.add_argument("--result", default="", help="结果 CSV 或运行目录，默认取最新一次运行")
    parser.add_argument("--out", default="", help="输出 HTML 路径，默认与结果同目录 report_<源文件名>.html")
    args = parser.parse_args()

    if args.result:
        path = Path(args.result)
        if not path.is_absolute():
            path = (EVAL_DIR / path).resolve()
        if path.is_dir():
            path = path / "result.csv"
    else:
        path = latest_result()
        if path is None:
            raise SystemExit(f"还没有可用的评估结果，先运行 eval.py（目录：{RESULT_DIR}）")

    if not path.exists():
        raise SystemExit(f"结果文件不存在：{path}")

    rows = load_rows(path)
    out = Path(args.out) if args.out else path.with_name(f"report_{path.stem}.html")
    out.write_text(build_html(path, rows), encoding="utf-8")
    print(f"报告已生成：{out}")


if __name__ == "__main__":
    main()
