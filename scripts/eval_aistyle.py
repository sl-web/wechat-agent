"""用历史文章标定「表达自然度」评分器的基线分布(只读)。

为什么需要这一步
----------------
`aistyle.py` 里的阈值区间目前是经验初值。照搬别人的经验值是危险的:
不同号、不同题材,语言习惯差别很大,阈值不合适就会把正常写法判成机器味。
所以先用**自己库里已发布的文章**跑一遍,看清真实分布,再据此调阈值。

用法:
    python scripts/eval_aistyle.py                # 默认取最近 20 篇
    python scripts/eval_aistyle.py --limit 50     # 取更多
    python scripts/eval_aistyle.py --json out.json

⚠️ 只读:只做 SELECT,不改任何数据。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.db import connect  # noqa: E402
from app.generator import aistyle  # noqa: E402

# 只统计真正写出来的稿子;generation_failed 的正文可能是空的
STATUSES = ("generated", "edited", "approved", "pushed", "published", "backfilled")


def load_articles(limit: int) -> list[dict]:
    conn = connect()
    try:
        placeholders = ",".join("?" * len(STATUSES))
        rows = conn.execute(
            f"""SELECT id, title, lead, thesis, body, quote, cta, status, created_at
                FROM articles
                WHERE status IN ({placeholders})
                  AND body IS NOT NULL AND length(body) > 300
                ORDER BY id DESC LIMIT ?""",
            (*STATUSES, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    arts = load_articles(args.limit)
    if not arts:
        print("库里没有可评估的文章(需要 body > 300 字且状态正常)")
        return 1

    print(f"评估 {len(arts)} 篇文章\n")
    header = f"{'ID':>5}  {'ai':>5}  {'human':>5}  {'level':<6}  {'字':>5}  标题"
    print(header)
    print("-" * len(header))

    scores: list[float] = []
    per_metric: dict[str, list[float]] = {}
    skipped_count: dict[str, int] = {}
    rows_out: list[dict] = []

    for a in arts:
        rep = aistyle.analyze(a)
        if not rep.get("ok"):
            print(f"{a['id']:>5}  {'--':>5}  {'--':>5}  {'skip':<6}  "
                  f"{len(a.get('body') or ''):>5}  {rep.get('reason', '')[:40]}")
            continue
        scores.append(rep["ai_score"])
        for k, m in rep["metrics"].items():
            if m.get("score") is None:
                skipped_count[k] = skipped_count.get(k, 0) + 1
            else:
                per_metric.setdefault(k, []).append(m["value"])
        title = (a.get("title") or "")[:26]
        print(f"{a['id']:>5}  {rep['ai_score']:>5}  {rep['human_score']:>5}  "
              f"{rep['level']:<6}  {len(a.get('body') or ''):>5}  {title}")
        rows_out.append({"id": a["id"], "status": a["status"], **rep})

    if not scores:
        print("\n没有一篇通过最小长度门槛,无法统计")
        return 1

    print("\n" + "=" * 60)
    print(f"ai_score:  中位 {statistics.median(scores):.1f}   "
          f"均值 {statistics.fmean(scores):.1f}   "
          f"范围 {min(scores):.1f}~{max(scores):.1f}")

    print("\n各维度实测值(中位数):")
    spans = aistyle._SPANS
    for key in ("sentence_cv", "para_cv", "cliche_groups",
                "strong_words", "concreteness", "head_repeat"):
        vals = per_metric.get(key) or []
        if not vals:
            print(f"  {key:<16} 全部跳过({skipped_count.get(key, 0)} 篇)")
            continue
        med = statistics.median(vals)
        lo, hi = spans[key]
        # 统一约定:lo 是「最像 AI」那端。中位数贴近 lo 说明这一维普遍偏差,
        # 要么阈值不合身,要么提示词真的在引导机器写法 —— 需要看原文再判断。
        span = abs(hi - lo)
        near_ai = span > 0 and abs(med - lo) <= span * 0.2
        flag = "  ← 中位数贴近「最像 AI」端" if near_ai else ""
        print(f"  {key:<16} 中位 {med:<7.3f} 区间[{lo}, {hi}]  n={len(vals)}{flag}")

    if args.json:
        Path(args.json).write_text(
            json.dumps(rows_out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n明细已写入 {args.json}")

    print("\n提示:如果某维度的中位数几乎都顶在区间端点,"
          "说明阈值和你的实际写法不匹配,应调 _SPANS 而不是去改提示词。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
