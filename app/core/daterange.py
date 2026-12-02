"""时间范围参数:全站统一的口径(默认当天)。

为什么要统一:**"今天"到底怎么算,各页面必须一致** ——
否则看板说今日 57 条、文章库说今日 3 篇、分析报告又是另一批,用户没法对账。

约定:
- `today`(默认)= 本地时区的今天;
- `7d` / `30d` = **含今天的最近 N 天**(不是"往前推 N 天到昨天");
- `all` = 不限时间(看全部累积信息);
- `custom` = 用户自选区间,必须同时给 `date_from` / `date_to`(闭区间,含两端)。

日期一律按 `date(某列)` 比较,所以各表字段存的是日期串还是时间串都不影响。

⚠️ `custom` 的三条保护(都来自误用代价):
1. 起止顺序写反(2026-12-01 ~ 2026-11-01)→ **自动交换**,不报错也不算空;
2. 缺一端 → 退化成"只约束另一端"(from 缺失=不限起点,to 缺失=今天);
3. 格式不合法 → 退化成默认范围,绝不让非法串进 SQL。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

# 允许的取值;前端只认这几个
RANGES: tuple[str, ...] = ("today", "7d", "30d", "all", "custom")
DEFAULT_RANGE = "today"

RANGE_LABELS = {
    "today": "今天",
    "7d": "近 7 天",
    "30d": "近 30 天",
    "all": "全部时间",
    "custom": "自定义",
}


def parse_day(value: str | None) -> date | None:
    """宽松解析 `YYYY-MM-DD`(也接受 `YYYY/MM/DD`)。非法值返回 None,绝不抛异常。"""
    raw = str(value or "").strip()
    if not raw:
        return None
    raw = raw.replace("/", "-").split(" ")[0]
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def normalize_range(value: str | None) -> str:
    """把外部传入的值收敛到白名单内,非法值一律按默认(当天)处理。"""
    key = str(value or "").strip().lower()
    return key if key in RANGES else DEFAULT_RANGE


def range_bounds(
    value: str | None,
    today: date | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> tuple[str | None, str | None]:
    """返回闭区间的 (起始日, 结束日);`all` 返回 (None, None) 表示不加时间条件。"""
    key = normalize_range(value)
    end_today = today or date.today()

    if key == "all":
        return None, None

    if key == "custom":
        lo = parse_day(date_from)
        hi = parse_day(date_to)
        # 只有一端时:给起点 = 不限起点(退回 None),给终点 = 截止今天
        if lo and hi and lo > hi:
            lo, hi = hi, lo              # 顺序写反自动交换
        if not lo and not hi:
            return None, None            # 两端都无法解析 → 当作全部时间,不误杀数据
        return (
            lo.isoformat() if lo else None,
            hi.isoformat() if hi else end_today.isoformat(),
        )

    days = {"today": 1, "7d": 7, "30d": 30}[key]
    return (end_today - timedelta(days=days - 1)).isoformat(), end_today.isoformat()


def range_label(
    value: str | None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> str:
    """给人看的范围名。custom 时尽量回显实际区间,而不是干巴巴一个"自定义"。"""
    key = normalize_range(value)
    if key != "custom":
        return RANGE_LABELS[key]
    lo, hi = range_bounds(key, date_from=date_from, date_to=date_to)
    if not lo and not hi:
        return "自定义(全部)"
    if lo and hi:
        return f"{lo} ~ {hi}" if lo != hi else lo
    return f"{hi} 之前" if hi else f"{lo} 之后"
