"""按内容相关性把新闻聚成"同一件事",而不是按关键词打标签。

## 为什么换掉关键词聚类

旧做法是"标题里出现 AI 就归到 AI 簇",再取命中最长的词当主题名。实测后果:

- `#1 AI` 一个簇吃掉 100 条(全是互不相干的新闻),其余簇只有 4~15 条;
- 每条的 `summary` 是"围绕 X 展开事件回顾与影响解读"——同一句话换主语;
- 人看完这份报告,仍然不知道"今天到底有几件事在发生"。

关键词聚类回答的是"这条属于哪个品类",而用户要的是"今天哪几件事在刷屏、各家怎么说"。
这是两个不同的问题,前者再准也没用。

## 这套算法怎么做

1. **切词**:中文按 **2-gram / 3-gram**(零依赖,不引 jieba),英文/数字按 token;
   丢弃首尾含虚词的 bigram(「的消」「息」这类半词)——否则向量里全是噪声。
2. **加权**:标题 token ×2.5、摘要 ×1.0。标题是作者对"这件事"的最高概括。
3. **TF-IDF**:语料级 IDF,天然压掉「AI」「公司」「表示」这类满篇都是的词。
   这是"AI 簇吃掉 100 条"问题的根治办法 —— 高频词自动失去区分力。
4. **相似度**:余弦 + **实体桥接**加成。两条新闻共享一个稀有实体(「Anthropic」),
   即使措辞完全不同也大概率在讲同一件事;共享「AI」则不算,因为那是满篇都有。
5. **聚类**:质心扩张(leader clustering)。按热度从高到低取种子,把与**簇质心**
   足够相似的条目吸进来,并额外要求与簇内平均相似度达标 —— 防止"A像B、B像C、
   于是A和C被链成一簇"的蔓延。
6. **命名**:取簇内 TF-IDF 权重和最高、且在本簇出现率 ≥40% 的 2~3 个 token。
   「人形机器人」「Anthropic」这类词会自己浮上来,不需要人工维护词表。

## 边界

- 纯本地计算,零 LLM 调用(200 条实测 <0.4s),所以可以随时按时间范围重算。
- 不追求"分得对",追求"分得有用":宁可有 3 条噪声单列,也不要为了凑簇把
  不相关的东西强行合并 —— 用户点开一个簇发现里面是杂货,下次就不信这份报告了。
"""
from __future__ import annotations

import math
import re
from collections import Counter
from datetime import date, datetime

# ---------------------------------------------------------------- 切词

# 虚词单字:出现在 bigram 的首位或末位即丢弃。
# ⚠️ 只能放**单字**。曾经把「如果」「因为」这类多字词混进来,导致「因果」被判虚词误杀。
_PARTICLES = set(
    "的了是在和与或也就都被把对从到以为而及等着过吗呢吧啊么之其该这那"
    "些个们不没很更最再又还只才仅将要会可能并且但如所因此然否并且"
)

# 整体无信息量的 bigram(两个虚词都不含,但组合起来仍无意义)
_STOP_BIGRAMS = {
    "什么", "可以", "已经", "目前", "表示", "认为", "进行", "相关", "方面",
    "情况", "时候", "一个", "我们", "他们", "自己", "这个", "那个", "没有",
    "不是", "就是", "还是", "以及", "这些", "那些", "其中", "通过", "根据",
    "由于", "关于", "对于", "虽然", "但是", "而且", "或者", "不会", "需要",
    "应该", "如何", "怎么", "今日", "昨日", "消息", "报道", "记者", "编辑",
    "来源", "点击", "查看", "更多", "全文", "原文", "标题", "摘要",
    # ⚠️ 体裁词:它们描述"这是什么类型的稿子",不描述"讲的是哪件事"。
    # 不加这批词会出现"三篇『实测』类稿件被当成同一事件"的误聚(实测踩过:
    # DeepSeek 评测 / Qwen4 炒股 / MAGI-2 上手 被聚成一个簇)。
    "实测", "上手", "体验", "评测", "测评", "测试", "发布", "官宣", "宣布",
    "推出", "上线", "开启", "新增", "支持", "正式", "首次", "最新", "刚刚",
    "一文", "盘点", "汇总", "解读", "分析", "观察", "评论", "专访", "对话",
    "独家", "重磅", "突发", "快讯", "热点", "关注", "揭秘", "曝光", "回应",
}

_ASCII_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9\.\+\-]{1,19}")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
_NUM = re.compile(r"\d+(?:\.\d+)?")

# 中文标题里夹着的分隔符/部首会被当成汉字连进 bigram,
# 切出「丨李」「·李娜」这种半词当主题名(实测踩过)。先统一清成空格。
_SEP_TRANS = str.maketrans({c: " " for c in "丨|·・—–…“”‘’《》〈〉【】（）()、，。！？；：~～/\\"})

# 实体:连续大写英文(Anthropic/OpenAI/GPT-5) 或 中文机构名
_ENTITY = re.compile(
    r"[A-Z][A-Za-z0-9\.\+\-]{1,19}"
    r"|[\u4e00-\u9fff]{2,6}(?:公司|集团|大学|研究院|实验室|银行|基金|科技|官方)"
)

# 标题权重:作者对"这件事"的最高概括,比摘要更能定义主题
_W_TITLE = 2.5
_W_SUMMARY = 1.0


def _drop_bigram(bg: str) -> bool:
    if bg in _STOP_BIGRAMS:
        return True
    return bg[0] in _PARTICLES or bg[1] in _PARTICLES


def tokenize(text: str) -> Counter:
    """切词并计频。中文 2-gram + 3-gram,英文/数字保留原 token。"""
    raw = (text or "").translate(_SEP_TRANS)
    low = raw.lower()
    out: Counter = Counter()

    # 英文/数字 token:信息密度高,原样保留(小写),同时记一份大写形式供实体识别
    for w in _ASCII_TOKEN.findall(raw):
        out[f"#{w.lower()}"] += 1.5

    # 中文:2-gram 为主,3-gram 补足「人形机器人」这类固定说法
    for run in _CJK_RUN.findall(low):
        n = len(run)
        for i in range(n - 1):
            bg = run[i:i + 2]
            if not _drop_bigram(bg):
                out[bg] += 1.0
        for i in range(n - 2):
            tg = run[i:i + 3]
            # 3-gram 只保留首尾都不是虚词的,且不重复贡献
            if tg[0] in _PARTICLES or tg[-1] in _PARTICLES:
                continue
            if tg in _STOP_BIGRAMS:
                continue
            # 3-gram 更接近完整词(「李彦宏」「人形机器人」),权重给到接近 2-gram
            out[tg] += 0.85

    return out


def entities(text: str) -> set[str]:
    """抽取可用于「实体桥接」的专有名词。"""
    return {m.group(0) for m in _ENTITY.finditer(text or "")}


def _doc_tokens(topic: dict) -> Counter:
    title = topic.get("title") or ""
    summary = topic.get("summary") or ""
    doc: Counter = Counter()
    for k, v in tokenize(title).items():
        doc[k] += v * _W_TITLE
    for k, v in tokenize(summary).items():
        doc[k] += v * _W_SUMMARY
    return doc


# ---------------------------------------------------------------- TF-IDF


def _build_idf(docs: list[Counter]) -> dict[str, float]:
    n = len(docs)
    df: Counter = Counter()
    for d in docs:
        for k in d:
            df[k] += 1
    return {k: math.log((1.0 + n) / (1.0 + v)) + 1.0 for k, v in df.items()}


def _vector(doc: Counter, idf: dict[str, float]) -> dict[str, float]:
    vec = {k: (1.0 + math.log(v)) * idf.get(k, 1.0) for k, v in doc.items() if v > 0}
    norm = math.sqrt(sum(x * x for x in vec.values())) or 1.0
    return {k: x / norm for k, x in vec.items()}


def _cos(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(k, 0.0) for k, x in a.items())


# ---------------------------------------------------------------- 时间


def _day_of(topic: dict) -> date | None:
    for key in ("pub_at", "fetch_date", "published_at"):
        raw = str(topic.get(key) or "").strip()
        if not raw:
            continue
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(raw[:19], fmt).date()
            except ValueError:
                continue
    return None


def _time_factor(d1: date | None, d2: date | None) -> float:
    """同一事件的多家报道通常在同几天内。跨得越远,越可能只是"同一个话题"。

    下限 0.82 —— 不硬性切断,因为 RSS 常延迟转载。
    """
    if not d1 or not d2:
        return 1.0
    gap = abs((d1 - d2).days)
    if gap <= 1:
        return 1.0
    return max(0.82, 1.0 - 0.018 * gap)


# ---------------------------------------------------------------- 聚类


def _entity_boost(ea: set[str], eb: set[str], ent_df: Counter, n: int) -> float:
    """共享稀有实体 → 强加成;共享「AI」这种满篇都有的 → 几乎不加成。"""
    shared = ea & eb
    if not shared:
        return 1.0
    best = 0.0
    for e in shared:
        df = ent_df.get(e, 1)
        rarity = 1.0 - (df - 1) / max(n - 1, 1)   # 只在 1 条里出现 → 1.0
        best = max(best, rarity)
    return 1.0 + 0.45 * best

# 新闻套话前缀。前半段带冒号/竖线(「独家丨…」「快讯:…」)可以连分隔符一起去掉;
# 后半段(消息称/网传/独家…)经常直接粘着主体(「消息称通芯智能…」),
# 只是**去掉套话本身**、保留后面的主体 —— 否则会切出「消息」这种没有信息量的残片(实测踩过)。
_PREFIX_JUNK = re.compile(
    r"^(?:"
    r"(?:独家|消息称|传闻|突发|重磅|快讯|最新|今日|网传)[丨|｜:：\s]+"
    r"|(?:消息称|网传|传闻|独家|快讯|突发|重磅)"
    r")"
)

# 体裁词:公共短语里出现它们,说明已经从"讲哪件事"滑到"这是什么稿子"了。
# 例:「英伟达推出 · 旨在帮」→ 在「推出」处截断,得到「英伟达」。
# ⚠️ 只放**多字**体裁词:曾经把单字「称」放进来,导致
# 「消息称通芯智能已完成数亿元融资」被截成「消息」。
_TRIM_WORDS = ("发布", "推出", "宣布", "上线", "旨在", "官宣", "回应",
               "表示", "已完成", "完成", "最新")


def _tidy(label: str, limit: int = 12) -> str:
    """把公共短语修成能当主题名的样子。

    三个问题都来自"最长公共子串"的副作用:
    - 会带上「独家丨」「消息称」这类新闻套话;
    - 会吃到「发布/推出/旨在」这类体裁词,主题变成半句话;
    - 可能停在英文单词中间(「AMD 收购 World L」)。
    """
    s = _PREFIX_JUNK.sub("", (label or "").strip())

    # 体裁词截断:保留它前面的主体(「字节跳动发布音频创作模型」→「字节跳动」)
    for w in _TRIM_WORDS:
        i = s.find(w)
        if i >= 2:          # 至少要留下 2 个字的主体,否则截了等于没截
            s = s[:i]
            break

    # 开头的数字/残留分隔符(「70·机器人公司…」这种切歪的片段)
    s = re.sub(r"^[\d\.\-·丨|\s、,]+", "", s)

    if len(s) > limit:
        cut = max(s.rfind(" "), s.rfind("、"), s.rfind("，"))
        cut = cut if cut >= 5 else limit
        # 截断点正好落在右引号前 → 多吞一格,别把「到“一脑多手」的收尾引号切掉
        while (cut < len(s) and s[cut] in _CLOSE2OPEN
               and s[:cut].count(_CLOSE2OPEN[s[cut]]) > s[:cut].count(s[cut])):
            cut += 1
        s = s[:cut]
    # 截断点落在英文单词中间 → 退回上一个空格
    if s and s[-1].isascii() and s[-1].isalpha():
        sp = s.rfind(" ")
        if sp >= 3:
            s = s[:sp]
    return _strip_edges(s)


# 名字两端不该留的分隔符。⚠️ 少了「·」的时候,界面上会看到
# 「字节跳动 ·」「Google ·」「英伟达 ·」这种尾巴悬空的标题(实测 15 个主题里有 3 个)。
_TRAIL_SEP = " 丨|:：、，,·-—\t"
_PAIRS = {"“": "”", "「": "」", "（": "）", "(": ")", "《": "》", "【": "】"}
_CLOSE2OPEN = {v: k for k, v in _PAIRS.items()}


def _strip_edges(s: str) -> str:
    """去掉首尾悬空的分隔符/未闭合的开引号。

    只处理"只有开没有闭"的引号:像「“一脑多机”到“一脑多手”」这样成对的必须原样保留。
    """
    s = (s or "").strip(_TRAIL_SEP)
    while s and s[-1] in _PAIRS:
        ch = s[-1]
        if s.count(ch) > s.count(_PAIRS[ch]):
            s = s[:-1].strip(_TRAIL_SEP)
        else:
            break
    return s


_CJK = re.compile(r"[\u4e00-\u9fff]")


def _is_head_at_boundary(tok: str, titles: list[str]) -> bool:
    """这个词在标题里是否"起步干净"(前面不是汉字)。

    用来挡掉从长词中间切出来的碎片:「院孵化」永远粘在「研究院孵化」的「究」后面,
    拼进主题名就变成「通芯智能 · 院孵化」;而「苏姿丰」前面是空格或标点,可以放心用。
    """
    hit = False
    for t in titles:
        i = t.find(tok)
        while i >= 0:
            hit = True
            if i == 0 or not _CJK.match(t[i - 1]):
                return True
            i = t.find(tok, i + 1)
    return not hit


def _common_phrase(titles: list[str], need: int, max_len: int = 14) -> str:
    """取簇内多条标题的**最长公共子串**,作为主题名。

    为什么不用 n-gram 打分:字符切片会跨词边界,把「百度李彦宏」切成「度李彦」。
    最长公共子串天然落在词边界上 —— 三条「百度李彦宏:...」的公共前缀就是
    「百度李彦宏」,不需要词典也知道这是个人名。

    只在出现率 >= need 的候选里挑最长的;都不满足就返回空串,交由上层兜底。
    """
    cands = [t for t in titles if t][:8]
    if len(cands) < need or need < 1:
        return ""

    # 从最长的标题作候选源:它更可能包含完整表述
    base = max(cands, key=len)
    limit = min(max_len, len(base))

    # need<=1:不存在"公共"可言(只有一条要类比),直接取最长标题的前半段。
    # 走子串搜索反而更差 —— 为了躲开末尾空格会整体错一位,切出「伟达」。
    if need <= 1:
        return base[:limit].strip()

    for size in range(limit, 2, -1):
        for i in range(len(base) - size + 1):
            sub = base[i:i + size]
            # 首尾带空格的片段一律不要:否则「 AI 泡沫」(6 字)会赢过
            # 「百度李彦宏」(5 字) —— 只因为多吞了一个空格就更"长"。
            if sub != sub.strip():
                continue
            if sub[0] in _PARTICLES or sub[-1] in _PARTICLES:
                continue
            if sub in _STOP_BIGRAMS or sub.isdigit():
                continue
            hit = sum(1 for t in cands if sub in t)
            if hit >= need:
                return sub.strip()
    return ""


def _name_cluster(member_idx: list[int], docs: list[Counter], idf: dict[str, float],
                  ent_sets: list[set[str]], n_all: int,
                  items: list[dict]) -> tuple[str, list[str]]:
    """给簇起一个**人能看懂**的名字。

    顺序:最长公共短语 > 专有名词(实体) > 高区分度 3-gram > 代表条目标题。
    「百度李彦宏」「AMD · 苏姿丰」这种名字读者一眼知道在讲谁,
    「加速 · 合作」则是算法视角,对人没有意义。
    """
    cnt = len(member_idx)
    # 单条簇不能要求"至少 2 条都有",否则永远凑不出名字(实测:194 个簇全叫"未归类")
    # 「至少几条都有」的门槛。⚠️ 只有**单条/两条**簇才降到 1 ——
    # 降到 1 等于放弃"公共"二字(任意子串都算命中),所以那条路直接走
    # 「最长标题的前半段」,不做子串搜索:否则会为了躲开边缘空格而整体错一位,
    # 把「英伟达推出 GeoNeMo…」截成「伟达」(实测)。
    need = 1 if cnt <= 2 else max(2, int(cnt * 0.4))

    titles = [(items[i].get("title") or "") for i in member_idx]

    # ---- 0) 最长公共短语(最可靠) ----
    phrase = _common_phrase(titles, need) if cnt >= 2 else ""

    # 按"出现在几条报道里"计数(不是总频次),否则一条长摘要能把权重堆上去
    df_in: Counter = Counter()
    for i in member_idx:
        for k in docs[i]:
            df_in[k] += 1

    # ---- 1) 实体 ----
    ent_in: Counter = Counter()
    for i in member_idx:
        for e in ent_sets[i]:
            ent_in[e] += 1
    ents = [
        (e, c) for e, c in ent_in.most_common(10)
        if c >= need and len(e) >= 3          # 滤掉 "AI"/"CEO" 这类过短的通名
    ]

    # ---- 2) 高区分度词组 ----
    # 3 字词优先:「李彦宏」「人形机器人」是完整词,2 字切片常跨词边界
    def word_score(kc: tuple[str, int]) -> float:
        k, c = kc
        base = idf.get(k, 1.0) * (1.0 + 0.25 * min(c, 6))
        return base * (1.35 if len(k) >= 3 else 1.0)

    cands = [(k, c) for k, c in df_in.items() if c >= need and len(k) >= 2]
    cands.sort(key=word_score, reverse=True)

    picked: list[str] = []
    for k, _c in cands:
        # 避免「人形」和「形机」这种重叠切片同时入选,也避免和实体重复
        if any(k in p or p in k for p in picked):
            continue
        picked.append(k)
        if len(picked) >= 3:
            break

    if phrase:
        label = _tidy(phrase)
        # 短语之外再补一个高区分度词,让标题更像"主题"而不是"人名"。
        # ⚠️ 只收 4 字以上、且"起步干净"的词:3 字切片几乎全是碎片
        # (「应用落」「院孵化」),拼上去反而更难读。
        extra = [
            _pretty(k) for k in picked
            if k not in phrase and phrase not in k and len(k) >= 4
            and _is_head_at_boundary(k, titles)
        ]
        if extra and len(label) <= 6:
            label = f"{label} · {extra[0]}"
    elif ents:
        head = ents[0][0]
        raw_head = head.lower()
        rest = [p for p in picked if raw_head not in p and p not in raw_head]
        label = " · ".join([head] + [_pretty(x) for x in rest[:1]])
    elif picked:
        label = " · ".join(_pretty(x) for x in picked[:2])
    else:
        # 兜底:用簇里热度最高那条标题的前半段 —— 总比"未归类"有用
        lead = max(
            (items[i] for i in member_idx),
            key=lambda t: float(t.get("heat_score") or 0),
            default=None,
        )
        title = ((lead or {}).get("title") or "").strip()
        label = title[:14] if title else "未归类"

    keys = [_pretty(x) for x in picked[:5]]
    return _tidy(label, 18), keys


def _pretty(token: str) -> str:
    """把内部 token 还原成给人看的写法。"""
    if token.startswith("#"):
        return token[1:]
    return token


def cluster_by_similarity(
    topics: list[dict],
    k_neighbors: int | None = None,
    max_cluster: int = 40,
    min_cohesion: float = 0.09,
) -> list[dict]:
    """按内容相似度聚类。返回簇列表,结构兼容旧 `cluster_by_keywords`。

    ⚠️ 阈值为什么不用固定值:中文短标题的 2-gram 余弦天然很低 ——
    实测本库 19900 个 pair,中位 0.006、p99 只有 0.081。写死 0.30 的结果是
    **194 条新闻被切成 194 个簇**,等于没聚类(踩过)。所以改成两条自适应规则:

    1. **互近邻(mutual k-NN)**:i 是 j 的前 k 个最近邻、且 j 也是 i 的前 k 个
       —— 只要单向相似不算连接,天然防住"A像B、B像C 于是 A 和 C 被链成一簇"。
    2. **下限随语料走**:取全部 pair 的 p97 分位。语料整体越相似,下限越高。
    """
    items = [t for t in topics if (t.get("title") or "").strip()]
    if not items:
        return []

    docs = [_doc_tokens(t) for t in items]
    idf = _build_idf(docs)
    vecs = [_vector(d, idf) for d in docs]

    # 实体只从**标题**取。摘要里出现的会议名/地名常与事件无关,
    # 曾经让一簇「李彦宏」被命名为「APEC」(摘要里提了一次 APEC)。
    ent_sets = [entities(t.get("title") or "") for t in items]
    ent_df: Counter = Counter()
    for es in ent_sets:
        for e in set(es):
            ent_df[e] += 1

    days = [_day_of(t) for t in items]
    n = len(items)

    def sim(i: int, j: int) -> float:
        if i == j:
            return 1.0
        base = _cos(vecs[i], vecs[j])
        base *= _entity_boost(ent_sets[i], ent_sets[j], ent_df, n)
        base *= _time_factor(days[i], days[j])
        return min(base, 1.0)          # 实体加成后可能 >1,归一化

    def heat(i: int) -> float:
        try:
            return float(items[i].get("heat_score") or 0)
        except (TypeError, ValueError):
            return 0.0

    # ---- 1. 算出全部 pair,按相似度降序 ----
    pairs: list[tuple[float, int, int]] = []
    for i in range(n):
        for j in range(i + 1, n):
            s = sim(i, j)
            if s > 0:
                pairs.append((s, i, j))
    pairs.sort(reverse=True)

    if not pairs:
        components = [[i] for i in range(n)]
    else:
        vals = sorted(p[0] for p in pairs)
        # 语料足够大时用分位数自适应,太小则用固定值(百分位在小样本上不可靠)
        floor = max(vals[int(len(vals) * 0.97)], 0.05) if n >= 30 else 0.15
        k = k_neighbors or max(3, min(8, int(math.sqrt(n))))

        # 每个点的候选近邻(只保留过下限的边)
        cand: dict[int, list[tuple[float, int]]] = {i: [] for i in range(n)}
        valid: list[tuple[float, int, int]] = []
        for s, i, j in pairs:
            if s < floor:
                break
            cand[i].append((s, j))
            cand[j].append((s, i))
            valid.append((s, i, j))

        tops = {i: {j for _, j in sorted(cand[i], reverse=True)[:k]} for i in range(n)}
        edges = [(s, i, j) for s, i, j in valid if j in tops[i] and i in tops[j]]

        # ---- 2. 互近邻边做连通分量 ----
        parent = list(range(n))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for _s, i, j in edges:
            union(i, j)

        groups: dict[int, list[int]] = {}
        for i in range(n):
            groups.setdefault(find(i), []).append(i)
        components = list(groups.values())

    # ---- 3. 过大/过松的分量再切一次,免得一个簇吞掉半天新闻 ----
    def cohesion_of(members: list[int]) -> float:
        seq = [(a, b) for x, a in enumerate(members) for b in members[x + 1:]]
        if not seq:
            return 1.0
        return sum(sim(a, b) for a, b in seq) / len(seq)

    clusters: list[list[int]] = []
    order = sorted(range(n), key=heat, reverse=True)
    for comp in components:
        if len(comp) <= 2:
            clusters.append(comp)
            continue
        if len(comp) <= max_cluster and cohesion_of(comp) >= min_cohesion:
            clusters.append(comp)
            continue

        # 松散分量必须拆开 —— 否则会出现"11 条里混着海光和英伟达"这种杂烩簇,
        # 用户点进去发现是杂货,整份报告的可信度就没了。
        # 拆分门槛要比原门槛更严:拆出来的子簇必须真的更紧,否则拆了也白拆。
        within = max(min_cohesion * 1.5, 0.13)
        pool = set(comp)
        for seed in [i for i in order if i in pool]:
            if seed not in pool:
                continue
            group = [seed]
            pool.discard(seed)
            for j in [x for x in order if x in pool]:
                if len(group) >= max_cluster:
                    break
                if sum(sim(j, m) for m in group) / len(group) >= within:
                    group.append(j)
                    pool.discard(j)
            clusters.append(group)
        # 剩下的凑不成组的,逐条独立 —— 别再把它们硬塞回一个"其它"簇
        for j in sorted(pool):
            clusters.append([j])

    # ---- 4. 组装 ----
    out: list[dict] = []
    for members in clusters:
        label, keys = _name_cluster(members, docs, idf, ent_sets, n, items)
        heat_sum = sum(heat(i) for i in members)
        span_days = sorted(d for d in (days[i] for i in members) if d)
        out.append({
            "topic": label,
            "keyword": label,
            "keywords": keys,
            "count": len(members),
            "heat_sum": heat_sum,
            "cohesion": round(cohesion_of(members), 3),
            "time_span": (
                span_days[0].isoformat(), span_days[-1].isoformat()
            ) if span_days else ("", ""),
            "members": [items[i] for i in members],
        })

    # 多来源报道的簇排前面 —— 那才是"一件事被多家在讲",比单条高热度更值得看
    out.sort(key=lambda c: (c["count"] >= 2, c["count"], c["heat_sum"]), reverse=True)
    return out


# ---------------------------------------------------------------- 报告


def _sentence_points(c: dict, limit: int = 4) -> list[str]:
    """抽取式要点:优先带数字/引号的句子(信息密度高),而不是复述标题。"""
    import re as _re

    scored: list[tuple[float, str]] = []
    seen: set[str] = set()
    for m in c["members"]:
        raw = (m.get("summary") or "").strip()
        raw = _re.sub(r"^[【\[]?[\u4e00-\u9fa5A-Za-z0-9]{1,12}\s*\d{1,2}\s*月\s*\d{1,2}\s*日?消息[:：]?\s*", "", raw)
        for sent in _re.split(r"[。！？；]", raw):
            s = sent.strip()
            if len(s) < 10 or s in seen:
                continue
            seen.add(s)
            bonus = 0.0
            if _NUM.search(s):
                bonus += 1.2
            if "「" in s or '"' in s:
                bonus += 0.6
            if any(k in s for k in c.get("keywords", [])):
                bonus += 0.5
            scored.append((bonus + min(len(s), 60) / 60.0, s))
    scored.sort(key=lambda x: -x[0])
    return [s for _, s in scored[:limit]]


def build_report_v2(clusters: list[dict], total_topics: int, top_n: int = 6) -> dict:
    """生成分析报告:主题簇 + 当日主线 + 全局统计。

    结构在旧 `build_report` 之上**只增不改** —— 前端的 topic/hot_count/members/sample
    等字段照旧可用,新增 cohesion / keywords / time_span / points / threads。
    """
    from app.analyzer.type_advisor import suggest_type

    top = clusters[:top_n]
    # 不要把"单条簇"叫作噪声并公开展示 —— 每天本来就有大量独立新闻,
    # 152/200 是单条并不是算法失败。真正该报的是"多少条被合并进了多来源事件"。
    covered = sum(c["count"] for c in clusters if c["count"] >= 2)
    multi = sum(1 for c in clusters if c["count"] >= 2)

    report = {
        "date": date.today().isoformat(),
        "total_topics": total_topics,
        "clusters": len(clusters),
        "multi_article": multi,
        "covered": covered,
        "stats": {
            "avg_cohesion": round(
                sum(c["cohesion"] for c in top) / len(top), 3
            ) if top else 0.0,
            "largest": top[0]["count"] if top else 0,
            "multi_article": multi,
        },
        "threads": [],
        "topics": [],
    }

    for idx, c in enumerate(top):
        best = max(c["members"], key=lambda m: float(m.get("heat_score") or 0), default={})
        sources = sorted({(m.get("source") or "").strip() for m in c["members"] if (m.get("source") or "").strip()})
        members = [
            {
                "id": m.get("id"),
                "title": m.get("title"),
                "url": m.get("url"),
                "source": m.get("source"),
                "summary": (m.get("summary") or "")[:160],
                "heat": round(float(m.get("heat_score") or 0), 3),
                "virality": round(float(m.get("virality") or 0.5), 3),
            }
            for m in c["members"][:10]
        ]
        points = _sentence_points(c)
        topic_vir = max((float(m.get("virality") or 0.5) for m in c["members"]), default=0.5)

        # ⚠️ 别写"来自 N 家来源":本库 `source` 字段对 RSS 一律是 "rss",
        # 拿它数来源会得到"3 家来源"这种假数字(实际是 3 家媒体、同一个采集通道)。
        summary = f"{c['count']} 条报道指向同一事件"
        if c["cohesion"] >= 0.5:
            summary += ";各家说法高度一致"
        elif c["cohesion"] <= 0.28:
            summary += ";但措辞差异较大,值得对照原文看"
        if len(points) >= 2:
            summary += f";已提取 {len(points)} 条可引用的事实"

        report["topics"].append({
            "topic": c["topic"],
            "keywords": c.get("keywords", []),
            "hot_count": c["count"],
            "heat_sum": round(c["heat_sum"], 2),
            "cohesion": c["cohesion"],
            "time_span": c.get("time_span", ("", "")),
            "sources": sources,
            "suggested_angle": f"围绕「{c['topic']}」展开事件回顾与影响解读",
            "summary": summary,
            "points": points,
            "brief": points[0] if points else ((best.get("summary") or "")[:80]),
            "members": members,
            "virality": round(topic_vir, 3),
            "suggested_type": suggest_type(c["topic"], members),
            "sample": {
                "id": best.get("id"),
                "title": best.get("title"),
                "url": best.get("url"),
                "source": best.get("source"),
                "summary": (best.get("summary") or "")[:300],
            },
        })

    # ---- 当日主线:只取"多来源报道"的簇,单条新闻不算主线 ----
    threads = [c for c in clusters if c["count"] >= 2][:3]
    for c in threads:
        lead = max(c["members"], key=lambda m: float(m.get("heat_score") or 0), default={})
        report["threads"].append({
            "topic": c["topic"],
            "count": c["count"],
            "heat_sum": round(c["heat_sum"], 2),
            "cohesion": c["cohesion"],
            "headline": lead.get("title") or "",
            "sources": len({(m.get("source") or "") for m in c["members"]}),
        })

    return report
