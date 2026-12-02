"""对比「主题命名」几组规则的产出质量(只读,不改库)。

用法:python scripts/probe_names.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.analyzer import simcluster as sc  # noqa: E402
from app.analyzer.service import report_for_range  # noqa: E402

BASE_PREFIX = sc._PREFIX_JUNK
BASE_TRIM = sc._TRIM_WORDS


def names() -> list[str]:
    rep = report_for_range(range_key="all")
    r = rep.get("report") or {}
    return [t.get("topic") or "" for t in (r.get("topics") or [])]


def names_E() -> list[str]:
    """D 的规则 + 尾部悬空分隔符清理 + 补充词至少 4 字。"""
    out = []
    for n in names():
        n = (n or "").strip()
        n = n.rstrip("·丨|:：、，-— “”\"'「」（）、.。")
        out.append(n.strip())
    return out


VARIANTS: dict[str, tuple] = {
    "A 现状": (BASE_PREFIX, BASE_TRIM),
    "B 去单字体裁词": (BASE_PREFIX, tuple(w for w in BASE_TRIM if len(w) > 1)),
    "C B + 无分隔符套话": (
        re.compile(
            r"^(?:（?独家|消息称|网传|传闻|快讯|突发|重磅)[丨|｜:：\-—\s]*"
        ),
        tuple(w for w in BASE_TRIM if len(w) > 1),
    ),
    "D C + 谓语截断": (
        re.compile(
            r"^(?:（?独家|消息称|网传|传闻|快讯|突发|重磅)[丨|｜:：\-—\s]*"
        ),
        tuple(w for w in BASE_TRIM if len(w) > 1) + ("已完成", "完成", "拟", "将"),
    ),
}


def main() -> int:
    for label, (prefix, trim) in VARIANTS.items():
        sc._PREFIX_JUNK = prefix
        sc._TRIM_WORDS = trim
        print(f"\n== {label}")
        for i, n in enumerate(names(), 1):
            print(f"  {i:>2} {n}")
    # E:在 D 的基础上再清尾部悬空分隔符
    sc._PREFIX_JUNK = VARIANTS["D C + 谓语截断"][0]
    sc._TRIM_WORDS = VARIANTS["D C + 谓语截断"][1]
    print("\n== E D + 清尾部悬空符")
    for i, n in enumerate(names_E(), 1):
        print(f"  {i:>2} {n}")
    sc._PREFIX_JUNK = BASE_PREFIX
    sc._TRIM_WORDS = BASE_TRIM
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
