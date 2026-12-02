"""本地表达自然度测算(启发式)。

定位:**只产出建议,不参与合格判定。**

为什么要有这个模块
------------------
后台给文章打了"疑似 AI 生成"标记,但"像不像机器写的"原本是个主观判断,
改完提示词只能靠"感觉好像好一点"来验收。有了它,才能把这件事变成可比较的数字:
改之前跑一遍、改之后跑一遍,分数动没动一目了然。

为什么它**绝对不能判合格与否**
------------------------------
启发式指标必然误伤。这个项目已经踩过一次:违禁词用单字「最」把"最关键"判死,
白烧掉一整次 150 秒的生成,用户看到的是"生成卡住了"。
所以这里的分数只做两件事:①分高时触发一次额外润色;②在审核台展示给人看。
它**不进 `issues`、不计 `fail_count`、不触发熔断、不导致重新生成**。

三条保护(缺一条都会误杀)
------------------------
1. 样本不足 → 该维度跳过,权重重新归一化(短稿不该被判"段落太整齐")
2. 清单文整体豁免 → `- ` 行 ≥6 且小节 ≤3,这类文章天然整齐,是正常写法
3. 任何异常 → 返回 {"ok": False},**绝不让评分器把生成搞挂**

指标口径
--------
每个维度都算一个 0~100 的"机器味"分(越高越像 AI),加权平均得到 ai_score;
human_score = 100 - ai_score,那是给人看的那个数。

阈值区间(`_SPANS`)是目前按经验给的初值,**必须用自己的历史文章重新标定**
(见 `scripts/eval_aistyle.py`),不要照搬外部经验值。
"""
from __future__ import annotations

import re
import statistics
from collections import Counter

VERSION = 1

# 正文短于这个长度不做判定:样本太少,方差类指标没有意义
MIN_BODY_CHARS = 600
MIN_SENTENCES = 10
MIN_PARAGRAPHS = 5

# ai_score 分档(高 = 机器味重)
LEVEL_HIGH = 62
LEVEL_MEDIUM = 45

# 各维度「最像 AI 的取值 → 最像人的取值」。
# ⚠️ 一律是「左端最像 AI、右端最像人」——不论是正向指标(越大越好)还是
#    反向指标(越小越好),都按这个方向摆,映射函数只有一套,不容易搞反。
#    (第一版把反向指标的方向写反了:0 个套话被判成满分机器味。)
_SPANS: dict[str, tuple[float, float]] = {
    "sentence_cv": (0.30, 0.55),        # 变异系数,越大越像人
    "para_cv": (0.25, 0.55),
    "cliche_groups": (3, 0),            # 命中的套话「组」数,越少越像人
    "strong_words": (3, 0),             # 不同强 AI 词种类,越少越像人
    "concreteness": (2.0, 12.0),        # 每千字具体信息点,越多越像人
    "head_repeat": (3, 0),              # 相同段首的段落数,越少越像人
}

_WEIGHTS = {
    "sentence_cv": 22,
    "para_cv": 14,
    "cliche_groups": 24,
    "strong_words": 22,
    "concreteness": 18,
    "head_repeat": 10,
}

# ---- 套话:按「组」命中,同组多个成员只算 1 组 ----
# ⚠️ 只有同一组里出现 ≥2 个成员才算命中(单独一个"首先"可能只是时间顺序,如"首先发现于 2023 年")
_CLICHE_GROUPS: dict[str, tuple[str, ...]] = {
    "序数推进": ("首先", "其次", "再次", "再者", "最后"),
    "总结收尾": ("综上所述", "总而言之", "总的来说", "由此可见", "综上"),
    "引起注意": ("值得注意的是", "需要指出的是", "不难看出", "可以看出", "不得不说"),
    "两面讨好": ("一方面", "另一方面"),
    "递进堆叠": ("不仅如此", "更重要的是", "与此同时"),
}
# 单次出现即算命中(这些词组本身没有第二种用法)
_CLICHE_SOLO = ("综上所述", "总而言之", "总的来说", "由此可见", "值得注意的是",
                "不难看出", "需要指出的是")

# ---- 强 AI 词:只统计「不同词的种类数」,不算出现次数 ----
# 这些词在正常中文里几乎不出现,是模型语言模型的高频口癖。
STRONG_AI_WORDS = (
    "赋能", "抓手", "闭环", "颗粒度", "生态位", "底层逻辑", "顶层设计",
    "组合拳", "护城河", "范式转移", "飞轮", "心智", "锚点", "破局点",
    "第二曲线", "降维打击", "价值锚", "壁垒", "打通链路", "形成合力",
)
# 弱词:行业通用词,科技评论正常会用。**只提示、不计分** —— 计分会大面积误杀
WEAK_AI_WORDS = (
    "维度", "链路", "生态", "矩阵", "沉淀", "对齐", "落地", "势能",
    "体系化", "结构化", "复用", "抽象",
)

# 段首同构:这些虚词开头的句子是正常中文,不参与统计
_HEAD_WHITELIST = ("这", "那", "但", "而", "所以", "因此", "如果", "当",
                   "对于", "因为", "于是", "可", "也", "就", "在", "从",
                   "他", "她", "它", "你", "我", "有", "没", "要", "把")

_QUOTE_RE = re.compile(r"[“\"「]([^”\"」]{2,60})[”\"」]")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?\s*%?")
_SENT_SPLIT = re.compile(r"[。！？；!?;\n]+")
_PARA_SPLIT = re.compile(r"\n\s*\n")


# ============================================================
# 清洗:统计前必须把"排版骨架"摘掉,否则会把小标题当成句子
# ============================================================
def _clean_body(body: str) -> tuple[str, list[str], int, int]:
    """返回 (用于统计的正文, 原始段落列表, 列表行数, 小节数)。"""
    lines = (body or "").split("\n")
    kept: list[str] = []
    bullets = 0
    headings = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            kept.append("")
            continue
        if s.startswith("#"):
            headings += 1
            continue
        if s.startswith(("- ", "* ", "• ")) or re.match(r"^\d+[.、)]\s", s):
            bullets += 1
            continue
        if s.startswith(":::"):          # markdown.py 的容器标记
            continue
        kept.append(s)
    text = "\n".join(kept)
    text = text.replace("**", "").replace("__", "")
    return text, kept, bullets, headings


def _sentences(text: str) -> list[str]:
    out = []
    for s in _SENT_SPLIT.split(text):
        s = s.strip()
        if len(s) >= 2:
            out.append(s)
    return out


def _paragraphs(lines: list[str]) -> list[str]:
    paras, buf = [], []
    for ln in lines:
        if ln.strip():
            buf.append(ln.strip())
        elif buf:
            paras.append(" ".join(buf))
            buf = []
    if buf:
        paras.append(" ".join(buf))
    return paras


# ============================================================
# 单项指标
# ============================================================
def _cv(values: list[int]) -> float | None:
    """变异系数 = 标准差 / 均值。人类写作通常 0.4~0.7,模型输出常在 0.25~0.35。"""
    if len(values) < 2:
        return None
    mean = statistics.fmean(values)
    if mean <= 0:
        return None
    return statistics.pstdev(values) / mean


def _cliche_groups(text: str) -> tuple[int, dict[str, list[str]]]:
    """命中的套话「组」数。引号内的文字不计(那可能是引用别人的原话)。"""
    stripped = _QUOTE_RE.sub("", text)
    hits: dict[str, list[str]] = {}
    for group, words in _CLICHE_GROUPS.items():
        found = [w for w in words if w in stripped]
        if len(found) >= 2 or (len(found) == 1 and found[0] in _CLICHE_SOLO):
            hits[group] = found
    solo = [w for w in _CLICHE_SOLO if w in stripped]
    if solo:
        hits.setdefault("总结收尾", [])
        hits["总结收尾"] = sorted(set(hits["总结收尾"]) | set(solo))
    return len(hits), hits


def _strong_words(text: str) -> dict[str, int]:
    return {w: text.count(w) for w in STRONG_AI_WORDS if w in text}


def _weak_words(text: str) -> dict[str, int]:
    return {w: text.count(w) for w in WEAK_AI_WORDS if w in text}


def _concreteness(text: str, chars: int) -> float:
    """每千字的具体信息点数:数字 + 引号内片段。

    只数这两类。机构名没有可靠的本地识别办法,硬做会大量误判;
    数字和引述已经能代表"这篇有没有实指"。
    """
    if chars <= 0:
        return 0.0
    points = len(_NUM_RE.findall(text)) + len(_QUOTE_RE.findall(text))
    return round(points / (chars / 1000.0), 2)


def _quote_ratio(text: str) -> float:
    """引号内文字占全文的比例。

    大量直接引语会让句长分布变碎,那是正常写法 —— 让它跳过句长维度,
    而不是被当成"机器人写作"。(第一版用「引号个数×20」比较句数,
    结果只要引 5 段话就整维度跳过,17/20 篇都被误跳。)
    """
    if not text:
        return 0.0
    inner = sum(len(m) for m in _QUOTE_RE.findall(text))
    return inner / max(len(text), 1)


def _head_repeat(paras: list[str]) -> tuple[int, dict[str, int]]:
    """相同 4 字开头的段落数。虚词开头跳过,那是正常中文。"""
    heads: Counter = Counter()
    for p in paras:
        s = p.strip()
        if len(s) < 6:
            continue
        if any(s.startswith(w) for w in _HEAD_WHITELIST):
            continue
        heads[s[:4]] += 1
    dup = {k: v for k, v in heads.items() if v >= 3}
    return (max(dup.values()) if dup else 0), dup


def _score_span(value: float, lo: float, hi: float) -> float:
    """把取值映射成 0~100 的机器味分。

    统一约定:`lo` = 最像 AI 的那端,`hi` = 最像人的那端。
    所以映射只有一套 —— 落在 lo 得 100 分,落在 hi 得 0 分。
    正向、反向指标的区别只体现在 _SPANS 里两个数的大小顺序上。
    """
    if hi == lo:
        return 0.0
    t = (value - lo) / (hi - lo)
    t = max(0.0, min(1.0, t))
    return round((1 - t) * 100, 1)


# ============================================================
# 主入口
# ============================================================
def analyze(article: dict, facts: dict | None = None) -> dict:
    """测算一篇文章的表达自然度。**永不抛异常**。

    article: {title, lead, thesis, body, quote, cta} —— 只统计 body
    facts:   `facts.extract_facts()` 的结果,可为 None。
             用来判断"这篇本来有没有数字可写"——没有数字的题材不该被判"不够具体"。

    返回:
      {ok, version, ai_score, human_score, level, metrics, targets, skipped}
      ok=False 时只带 reason,调用方应把 style 置 None,前端自然不渲染。
    """
    try:
        return _analyze(article, facts)
    except Exception as exc:  # noqa: BLE001
        # 评分器崩溃绝不能让生成失败 —— 它是观测工具,不是护栏
        return {"ok": False, "version": VERSION,
                "reason": f"{type(exc).__name__}: {exc}"[:160],
                "ai_score": None, "human_score": None, "level": "unknown",
                "metrics": {}, "targets": [], "skipped": []}


def _analyze(article: dict, facts: dict | None) -> dict:
    body = str((article or {}).get("body") or "")
    if len(body) < MIN_BODY_CHARS:
        return {"ok": False, "version": VERSION,
                "reason": f"正文过短({len(body)} 字 < {MIN_BODY_CHARS}),不做判定",
                "ai_score": None, "human_score": None, "level": "unknown",
                "metrics": {}, "targets": [], "skipped": []}

    text, lines, bullets, headings = _clean_body(body)
    chars = len(re.sub(r"\s", "", text))
    sents = _sentences(text)
    paras = _paragraphs(lines)

    # ---- 清单文整体豁免 ----
    # 盘点/清单类文章天然段落整齐、句子短小,那是正常写法,不是机器味。
    is_list_article = bullets >= 6 and headings <= 3

    metrics: dict[str, dict] = {}
    skipped: list[str] = []

    def _skip(name: str, why: str, neutral: bool = True) -> None:
        """跳过某个维度。

        ⚠️ 跳过**不等于**不计分。第一版把跳过的维度权重剔除再归一化,
        结果"只有 4 段"的文章反而拿到了更低的机器味分 —— 段落太少本来就
        该是可疑信号,剔除之后变成了奖励,两组文章没法横向比较。

        neutral=True  → 给中性 50 分(样本不足,不下判断,不奖不罚)
        neutral=False → 给 0 分(题材本身就这样,属于正常写法,明确不扣分)
        """
        metrics[name] = {
            "score": 50.0 if neutral else 0.0,
            "weight": _WEIGHTS[name],
            "skipped": why,
            "neutral": neutral,
        }
        skipped.append(name)

    # 1) 句长变异系数
    sent_lens = [len(s) for s in sents]
    if is_list_article:
        _skip("sentence_cv", "清单文豁免", neutral=False)
    elif len(sents) < MIN_SENTENCES:
        _skip("sentence_cv", f"有效句 {len(sents)} < {MIN_SENTENCES}")
    elif sent_lens and statistics.fmean(sent_lens) < 12:
        _skip("sentence_cv", "平均句长过短(简报体)")
    elif _quote_ratio(text) > 0.30:
        _skip("sentence_cv", "引述占比过高")
    else:
        cv = _cv(sent_lens)
        if cv is None:
            _skip("sentence_cv", "句长无法计算")
        else:
            lo, hi = _SPANS["sentence_cv"]
            metrics["sentence_cv"] = {
                "score": _score_span(cv, lo, hi), "value": round(cv, 3),
                "n": len(sents), "weight": _WEIGHTS["sentence_cv"], "skipped": None,
            }

    # 2) 段落长度变异系数
    para_lens = [len(p) for p in paras]
    if is_list_article:
        _skip("para_cv", "清单文豁免", neutral=False)
    elif len(paras) < MIN_PARAGRAPHS:
        _skip("para_cv", f"段落 {len(paras)} < {MIN_PARAGRAPHS}")
    else:
        cv = _cv(para_lens)
        if cv is None:
            _skip("para_cv", "段落长度无法计算")
        else:
            lo, hi = _SPANS["para_cv"]
            metrics["para_cv"] = {
                "score": _score_span(cv, lo, hi), "value": round(cv, 3),
                "n": len(paras), "weight": _WEIGHTS["para_cv"], "skipped": None,
            }

    # 3) 套话组
    groups, group_hits = _cliche_groups(text)
    lo, hi = _SPANS["cliche_groups"]
    metrics["cliche_groups"] = {
        "score": _score_span(groups, lo, hi), "value": groups,
        "hits": group_hits, "weight": _WEIGHTS["cliche_groups"], "skipped": None,
    }

    # 4) 强 AI 词(弱词只提示不计分)
    strong = _strong_words(text)
    lo, hi = _SPANS["strong_words"]
    metrics["strong_words"] = {
        "score": _score_span(len(strong), lo, hi), "value": len(strong),
        "hits": strong, "weak_hits": _weak_words(text),
        "weight": _WEIGHTS["strong_words"], "skipped": None,
    }

    # 5) 具体性密度
    #    题材本身没有数字时(纯观点/预测),拿密度判罚是冤枉的
    has_number_facts = True
    if facts and facts.get("ok"):
        has_number_facts = any(f.get("type") == "number" for f in facts.get("facts") or [])
    per_kchar = _concreteness(text, chars)
    if not has_number_facts:
        _skip("concreteness", "素材本身没有数字,不判具体性", neutral=False)
    else:
        lo, hi = _SPANS["concreteness"]
        metrics["concreteness"] = {
            "score": _score_span(per_kchar, lo, hi),
            "value": per_kchar, "weight": _WEIGHTS["concreteness"], "skipped": None,
        }

    # 6) 段首同构
    if is_list_article:
        _skip("head_repeat", "清单文豁免", neutral=False)
    elif len(paras) < MIN_PARAGRAPHS:
        _skip("head_repeat", f"段落 {len(paras)} < {MIN_PARAGRAPHS}")
    else:
        rep, prefixes = _head_repeat(paras)
        lo, hi = _SPANS["head_repeat"]
        metrics["head_repeat"] = {
            "score": _score_span(rep, lo, hi), "value": rep,
            "prefixes": prefixes, "weight": _WEIGHTS["head_repeat"], "skipped": None,
        }

    # ---- 加权 ----
    # 所有维度都有分数(真测出来的,或跳过时给的中性/正常分),
    # 所以权重始终是全集 —— 不同文章之间才可比。
    neutral_skips = sum(1 for m in metrics.values() if m.get("neutral"))
    total_w = sum(m["weight"] for m in metrics.values())
    if total_w <= 0:
        return {"ok": False, "version": VERSION, "reason": "所有权重为 0",
                "ai_score": None, "human_score": None, "level": "unknown",
                "metrics": metrics, "targets": [], "skipped": skipped}

    ai_score = round(
        sum(m["score"] * m["weight"] for m in metrics.values()) / total_w, 1
    )

    # 一半以上维度都是"样本不足"时,这个分数没有解释力,不如不报
    if neutral_skips >= 4:
        return {"ok": False, "version": VERSION,
                "reason": f"{neutral_skips} 个维度样本不足,不足以判定",
                "ai_score": None, "human_score": None, "level": "unknown",
                "metrics": metrics, "targets": [], "skipped": skipped}

    human_score = round(100 - ai_score, 1)
    level = "high" if ai_score >= LEVEL_HIGH else ("medium" if ai_score >= LEVEL_MEDIUM else "low")

    report = {
        "ok": True, "version": VERSION,
        "ai_score": ai_score, "human_score": human_score, "level": level,
        "metrics": metrics, "skipped": skipped, "chars": chars,
        "is_list_article": is_list_article, "neutral_skips": neutral_skips,
    }
    report["targets"] = targets(report)
    return report


# ============================================================
# 把指标翻成人能执行的指令
# ============================================================
def targets(report: dict, max_n: int = 3) -> list[str]:
    """挑出最差的几个维度,翻成润色时可以直接照做的中文指令。

    最多 3 条 —— 指令一多,模型会顾此失彼,改完反而更糟。
    """
    if not report or not report.get("ok"):
        return []
    # 跳过项不参与建议 —— 样本不足的维度给不出可执行的改法
    rows = [(k, m) for k, m in (report.get("metrics") or {}).items()
            if not m.get("skipped")]
    rows.sort(key=lambda kv: (kv[1]["score"] * kv[1]["weight"]), reverse=True)

    out: list[str] = []
    for key, m in rows:
        if len(out) >= max_n:
            break
        if m["score"] is None or m["score"] < 55:
            break

        if key == "sentence_cv":
            out.append("句子长度太均匀:把其中至少 5 句拆成 10 字以内的短句,"
                       "再让一两句拉到 60 字以上,不要连续三句长度接近。")
        elif key == "para_cv":
            out.append("段落长度太接近:至少有一段压到 25 字以内单独成段,"
                       "再让另一段写到 180 字左右。")
        elif key == "cliche_groups":
            names = "、".join(m.get("hits", {}).keys())
            out.append(f"删掉这些连接套路({names or '首先/其次/综上'}):"
                       "要并列就直接拆成短句或列表,不要用序数词推进。")
        elif key == "strong_words":
            words = "、".join(list(m.get("hits", {}).keys())[:5])
            out.append(f"「{words}」这类词是典型的套话,"
                       "换成具体动作或具体对象来说同一件事。")
        elif key == "concreteness":
            out.append("全篇太抽象:补充素材里已有的具体数字、时间或直接引述,"
                       "每 300 字至少落到一处可指认的事实;素材没有的不要编。")
        elif key == "head_repeat":
            prefixes = "、".join(list(m.get("prefixes", {}).keys())[:3])
            out.append(f"有多段用同样的开头({prefixes}),换掉其中一半的起句方式。")
    return out[:max_n]
