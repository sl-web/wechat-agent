"""聊天窗口:把现有能力包成模型能调用的工具。

设计原则
- **不重写业务**:每个 handler 都直接调既有的 service 函数(pipeline/analyzer/review/config),
  而不是反过来 HTTP 调自己的接口 —— 少一层序列化,也不会因为端口/鉴权多出一堆失败点。
- **长任务同步执行**:抓取/分析/生成在这里是**阻塞**到出结果再返回给模型。
  理由:agent 需要结果才能决定下一步("抓完再分析"必须拿到抓取结果);
  实测 fetch ≈ 15s、analyze < 2s、generate(关思考)≈ 20~150s,都在可接受范围。
  ⚠️ 但 pipeline_state 是**全局单例、begin() 无防重入**,所以调用前必须查 running,
  两个长任务并发会把进度条写乱。
- **不可逆的动作不直接做**:改写正文只生成「提案」,人点了才落库(见 approve_pending)。
"""
from __future__ import annotations

import json
from contextvars import ContextVar
from typing import Any, Callable

from app.core.config import get_all_config, get_config, set_config
from app.core.logger import get_logger

logger = get_logger("chat.tools")

# 当前会话 id。工具 handler 拿不到 FastAPI 的请求上下文,用 ContextVar 传最干净
# (线程安全,不用模块级可变全局变量)。
CURRENT_SESSION: ContextVar[str] = ContextVar("chat_session", default="")

# ---------------------------------------------------------------- 工具实现


def _running_stage() -> str:
    """当前是否有流水线在跑。返回阶段名,空闲返回空串。"""
    from app import pipeline_state as ps
    snap = ps.snapshot()
    return str(snap.get("stage") or "") if snap.get("running") else ""


def _pipeline(stage: str, source: dict | None = None) -> dict:
    from app.pipeline import run_pipeline
    busy = _running_stage()
    if busy:
        return {"ok": False, "busy": True,
                "error": f"流水线正忙(正在跑「{busy}」),等它结束再触发;避免两个任务互相覆盖进度。"}
    try:
        res = run_pipeline(stage, source=source)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return res if isinstance(res, dict) else {"ok": True, "result": res}


def tool_fetch_hotspots(limit: int | None = None) -> dict:
    """抓取热点(RSS)。limit 目前不生效,保留参数是为了以后按源限量。"""
    res = _pipeline("fetch")
    return {
        "ok": bool(res.get("ok")),
        "fetched": res.get("fetched") or res.get("crawled"),
        "duplicated": res.get("duplicated"),
        "error": res.get("error"),
        "hint": res.get("hint"),
        "sources": res.get("source_failed") or [],
    }


def tool_analyze_hotspots(limit_note: str = "") -> dict:
    """对已抓取的热点做聚类评分分析。"""
    res = _pipeline("analyze")
    return {
        "ok": bool(res.get("ok")),
        "scored": res.get("scored"),
        "clusters": res.get("clusters"),
        "error": res.get("error"),
        "hint": res.get("hint"),
    }


def tool_get_report(range: str = "today", date_from: str = "", date_to: str = "",
                    top_k: int = 8) -> dict:
    """读分析报告:主题、每条主题的报道数、可引用事实。"""
    from app.analyzer.service import report_for_range
    rng = (range or "today").lower()
    if rng not in ("today", "7d", "30d", "all", "custom"):
        rng = "today"
    rep = report_for_range(range_key=rng, date_from=date_from, date_to=date_to)
    report = rep.get("report") or {}
    topics = []
    for t in (report.get("topics") or [])[:max(1, min(int(top_k or 8), 20))]:
        topics.append({
            "topic": t.get("topic"),
            "hot_count": t.get("hot_count"),
            "time_span": t.get("time_span"),
            "topics_ids": [m.get("id") for m in (t.get("members") or [])][:10],
            "headline": (t.get("brief") or "")[:120],
            "points": (t.get("points") or [])[:3],
        })
    return {
        "ok": True,
        "range_label": rep.get("range_label"),
        "source_count": rep.get("source_count"),
        "total_topics": report.get("total_topics"),
        "multi_article": (report.get("stats") or {}).get("multi_article"),
        "topics": topics,
        "empty_reason": rep.get("empty_reason") or "",
    }


def tool_plan_theses(topic_ids: list[int] | None = None, n: int = 4) -> dict:
    """按选定素材产出候选论点(不写文章)。"""
    from app.pipeline import plan_theses
    ids = [int(i) for i in (topic_ids or []) if str(i).strip().isdigit()]
    if not ids:
        return {"ok": False, "error": "缺少 topic_ids。先用 get_report 拿素材 id 再调用。"}
    out = plan_theses({"topic_ids": ids}, n=max(1, min(int(n or 4), 6)))
    if not out.get("ok"):
        return {"ok": False, "error": out.get("error") or out.get("reason"),
                "hint": out.get("hint")}
    return {
        "ok": True,
        "cluster_topic": out.get("cluster_topic"),
        # ⚠️ 论点本身**没有 id 字段**(库里不存),这里按顺序编号,
        # 让模型能在下一句里说"用第 2 条论点",而不是把整段论点复述一遍。
        "theses": [
            {"no": i + 1, "thesis": t.get("thesis"), "angle": t.get("angle"),
             "support": t.get("support"), "type": t.get("type")}
            for i, t in enumerate(out.get("theses") or [])
        ],
        "recommended_type": out.get("recommended_type") or out.get("article_type"),
        "tensions": [{"id": x.get("id"), "title": x.get("title")}
                     for x in (out.get("tensions") or [])],
    }


def tool_generate_article(topic_ids: list[int] | None = None, thesis: str = "",
                          article_type: str = "", angle: str = "", summary: str = "",
                          cluster_topic: str = "") -> dict:
    """按素材 + 论点生成文章(落库为 generated,等人工审核)。"""
    ids = [int(i) for i in (topic_ids or []) if str(i).strip().isdigit()]
    if not ids:
        return {"ok": False, "error": "缺少 topic_ids:必须先用 get_report 选素材。"}
    src: dict = {"topic_ids": ids}
    if thesis:
        src["thesis"] = thesis
    if angle:
        src["angle"] = angle
    if summary:
        src["summary"] = summary
    if cluster_topic:
        src["cluster_topic"] = cluster_topic
    if article_type:
        src["article_type"] = article_type
    res = _pipeline("generate", source=src)
    return {
        "ok": bool(res.get("ok")),
        "article_id": res.get("article_id"),
        "article_title": res.get("article_title"),
        "error": res.get("error"),
        "hint": res.get("hint"),
    }


def tool_list_articles(status: str = "all", range: str = "7d", limit: int = 10) -> dict:
    """列出文章库里的文章(默认最近 7 天)。"""
    from app.review.service import list_articles
    rng = (range or "7d").lower()
    if rng not in ("today", "7d", "30d", "all"):
        rng = "7d"
    out = list_articles(status_filter=status or "all",
                        limit=max(1, min(int(limit or 10), 50)), range_key=rng)
    return {
        "ok": True,
        "range_label": out.get("range_label"),
        "total": out.get("total"),
        "status_counts": out.get("status_counts"),
        "rows": [
            {"id": r.get("id"), "title": r.get("title"), "status": r.get("status"),
             "created_at": r.get("created_at")}
            for r in (out.get("rows") or [])
        ],
    }


def tool_get_article(article_id: int) -> dict:
    """读一篇文章的标题/导语/正文(正文按段落编号返回,方便按段改)。"""
    from app.review.service import get_article
    art = get_article(int(article_id))
    if not art:
        return {"ok": False, "error": f"文章不存在: {article_id}"}
    body = (art.get("body") or "").replace("\r\n", "\n")
    paras = [p.strip() for p in body.split("\n") if p.strip()]
    return {
        "ok": True,
        "id": art.get("id"),
        "title": art.get("title"),
        "status": art.get("status"),
        "lead": (art.get("lead") or "")[:400],
        "thesis": art.get("thesis"),
        "article_type": art.get("article_type"),
        "word_count": len(body),
        "paragraphs": [{"no": i + 1, "text": p} for i, p in enumerate(paras)],
    }


def tool_set_writer_style(persona: str = "", stance: str = "", lens: str = "") -> dict:
    """改写作人设/视角/关注点(立即生效,影响后续生成)。

    ⚠️ 只用**用户点名的维度**。实测:用户只说"别老替厂商说话"(对应 stance),
    模型却顺手把 persona 和 lens 一起重写了 —— 一次对话把整份人设换掉,
    而且写进去的是模型自己编的套话。所以这里必须回执"改了哪几个键、从什么改成什么",
    让人一眼看出越权改动。
    """
    changed: dict[str, dict] = {}
    for key, val in (("writer_persona", persona), ("writer_stance", stance), ("writer_lens", lens)):
        new = (val or "").strip()
        if not new:
            continue
        old = str(get_config(key) or "")
        if new == old:
            continue
        set_config(key, new, updated_by="chat")
        changed[key] = {"before": old, "after": new}

    if not changed:
        return {"ok": True, "changed": {}, "note": "没有需要改的(要么没传字段,要么与现值相同)。"}

    note = f"已改 {len(changed)} 项,下次生成生效;已生成的文章不会自动变。"
    if len(changed) > 1:
        # 一次改多个维度多半是模型自作主张,提醒人核一下
        note += " ⚠️ 这次同时改了多项,请核对是否都是你要的 —— 只说了其中一项的话,把多余的还原。"
    return {"ok": True, "changed": changed, "note": note}


def tool_set_article_type(article_type: str) -> dict:
    """设默认论证姿态:industry_judgment/critical/teardown/forecast。"""
    from app.generator.prompt import ARGUMENT_MODES
    key = (article_type or "").strip()
    if key not in ARGUMENT_MODES:
        return {"ok": False, "error": f"不认识的姿态: {key}",
                "choices": list(ARGUMENT_MODES.keys())}
    set_config("article_type", key, updated_by="chat")
    return {"ok": True, "article_type": key,
            "note": f"默认姿态已改为「{key}」,下次生成生效。"}


def tool_list_templates() -> dict:
    """列出可用的文章格式模板。"""
    from app.generator.templates import list_templates
    cfg = get_all_config()
    return {
        "ok": True,
        "default_template": cfg.get("default_template"),
        "default_structure": cfg.get("default_structure"),
        "templates": [
            {"template_id": t.get("template_id"), "name": t.get("name"),
             "scene": t.get("scene"), "enabled": t.get("enabled")}
            for t in (list_templates() or [])
        ],
    }


def tool_set_template(template_id: str = "", structure_id: str = "") -> dict:
    """切换生成用的模板/结构。"""
    if template_id:
        from app.generator.templates import get_template
        if not get_template(template_id):
            return {"ok": False, "error": f"模板不存在: {template_id}"}
        set_config("default_template", template_id, updated_by="chat")
    if structure_id:
        set_config("default_structure", structure_id, updated_by="chat")
    if not (template_id or structure_id):
        return {"ok": False, "error": "template_id 与 structure_id 至少给一个。"}
    return {"ok": True, "template_id": template_id, "structure_id": structure_id,
            "note": "已切换,下次生成按新格式出稿。"}


# 配置项别名:模型很爱把 writer_persona 写成 persona。
# 实测:不给别名时它传 ["persona","stance","lens"],三个键都查不到 →
# 返回全 null → 它转头告诉用户"你没有设置写作风格",与事实完全相反。
_CONFIG_ALIAS = {
    "persona": "writer_persona",
    "stance": "writer_stance",
    "lens": "writer_lens",
    "type": "article_type",
    "article_type_name": "article_type",
    "template": "default_template",
    "structure": "default_structure",
}


def tool_get_config(keys: list[str] | None = None) -> dict:
    """读配置。不给 keys 就返回**生成相关**的常用项。

    ⚠️ 不能默认返回全量 44 项:实测一次就把 rss_feeds 全量灌进上下文,
    几千字白烧,还容易让模型跑题去聊信息源。全量要显式传 keys。
    """
    hidden = {"mp_cookie", "llm_api_key", "storage_state"}
    cfg = get_all_config() or {}
    common = ("writer_persona", "writer_stance", "writer_lens", "article_type",
              "default_template", "default_structure", "top_n", "keywords",
              "anti_recap_guard", "share_hooks_enabled", "daily_articles")
    if keys:
        out: dict = {}
        unknown: list[str] = []
        for k in keys:
            key = _CONFIG_ALIAS.get(str(k), str(k))
            if key in hidden:
                continue
            if key in cfg:
                out[key] = cfg.get(key)
            else:
                unknown.append(str(k))
        res = {"ok": True, "config": out}
        if unknown:
            # 静默返回 null 会让模型断言"你没配置",必须让它看见"这个键我不认识"
            res["unknown_keys"] = unknown
            res["note"] = ("这些键不存在,别据此判断'没配置'。"
                           "已知键示例:writer_persona / writer_stance / writer_lens / "
                           "article_type / default_template / default_structure。")
        return res
    return {"ok": True, "config": {k: cfg.get(k) for k in common if k not in hidden},
            "note": "以上是生成相关的常用项;要看别的配置就传 keys 指定。"}


def tool_propose_rewrite(article_id: int, instruction: str,
                         field: str = "body") -> dict:
    """按用户指令改写文章,生成**待确认提案**(不落库)。

    ⚠️ 这里刻意不直接写库:review.edit_article 是**全量覆盖**、没有版本,
    改错了救不回来。所以只产出 before/after,等人点「应用」。
    """
    from app.chat import agent as agent_mod  # 延迟导入,避免循环
    from app.chat import session as chat_session
    from app.review.service import get_article
    art = get_article(int(article_id))
    if not art:
        return {"ok": False, "error": f"文章不存在: {article_id}"}
    field = field if field in ("body", "title", "lead", "quote", "cta") else "body"
    before = str(art.get(field) or "")
    if not before.strip():
        return {"ok": False, "error": f"这篇的 {field} 是空的,没什么可改。"}
    after, err = agent_mod.rewrite_text(before, instruction or "让表达更自然、更具体",
                                        title=art.get("title") or "")
    if err:
        return {"ok": False, "error": err}
    if after.strip() == before.strip():
        return {"ok": False, "error": "改写结果与原文一致,没有需要改的地方。"}
    sid = CURRENT_SESSION.get()
    if not sid:
        return {"ok": False, "error": "没有活跃会话,无法记录提案。"}
    pid = chat_session.create_pending(sid, int(article_id), field, before, after, instruction)
    return {
        "ok": True,
        "pending_id": pid,
        "article_id": article_id,
        "field": field,
        "note": "已生成改写提案,**还没有写入文章**。等用户在界面上点「应用」才落库。",
        "preview": after[:300],
    }


# ---------------------------------------------------------------- 规格表
# 工具名 → (handler, 说明, JSON Schema 参数)
# ⚠️ 说明文字会直接进 prompt,写清楚"什么时候用"比写清"它做什么"更能减少误调用。

TOOLS: list[dict[str, Any]] = [
    {
        "name": "fetch_hotspots",
        "handler": tool_fetch_hotspots,
        "schema": {"type": "object", "properties": {
            "limit": {"type": "integer", "description": "最多抓多少条(可省略)"}}, "required": []},
        "desc": "立刻抓取最新热点(RSS,约 15 秒)。用户说『抓一下』『看看今天有什么新闻』时调用。",
    },
    {
        "name": "analyze_hotspots",
        "handler": tool_analyze_hotspots,
        "schema": {"type": "object", "properties": {}, "required": []},
        "desc": "对已抓取的热点做聚类评分(约 2 秒)。抓取之后要分析才有报告,用户说『分析一下』时调用。",
    },
    {
        "name": "get_report",
        "handler": tool_get_report,
        "schema": {"type": "object", "properties": {
            "range": {"type": "string", "enum": ["today", "7d", "30d", "all", "custom"],
                      "description": "时间范围,默认 today"},
            "date_from": {"type": "string", "description": "range=custom 时用,YYYY-MM-DD"},
            "date_to": {"type": "string", "description": "range=custom 时用,YYYY-MM-DD"},
            "top_k": {"type": "integer", "description": "返回前几个主题,默认 8"}},
            "required": []},
        "desc": "读分析报告(只读)。想知道『现在有哪些热点可写』『昨天分析了什么』时用。"
                "返回的 topics_ids 是后续选材/出论点的素材 id。",
    },
    {
        "name": "plan_theses",
        "handler": tool_plan_theses,
        "schema": {"type": "object", "properties": {
            "topic_ids": {"type": "array", "items": {"type": "integer"},
                          "description": "从 get_report 拿到的素材 id"},
            "n": {"type": "integer", "description": "候选论点个数,默认 4"}},
            "required": ["topic_ids"]},
        "desc": "按选定素材出候选论点(不写文章)。用户说『有什么角度』『给我几个论点』时调用。",
    },
    {
        "name": "generate_article",
        "handler": tool_generate_article,
        "schema": {"type": "object", "properties": {
            "topic_ids": {"type": "array", "items": {"type": "integer"}},
            "thesis": {"type": "string", "description": "选定的核心论点(强烈建议带上)"},
            "article_type": {"type": "string",
                             "enum": ["industry_judgment", "critical", "teardown", "forecast"]},
            "angle": {"type": "string"}, "summary": {"type": "string"},
            "cluster_topic": {"type": "string"}},
            "required": ["topic_ids"]},
        "desc": "生成一篇文章(落库为待审核,不会自动发布)。耗时 20~150 秒。"
                "用户说『写一篇』时调用;若有选定论点必须带 thesis。",
    },
    {
        "name": "list_articles",
        "handler": tool_list_articles,
        "schema": {"type": "object", "properties": {
            "status": {"type": "string", "description": "all/generated/approved/pushed/published/edited/rejected"},
            "range": {"type": "string", "enum": ["today", "7d", "30d", "all"]},
            "limit": {"type": "integer"}},
            "required": []},
        "desc": "列文章(只读)。用户说『我最近写了什么』『哪几篇还没审』时用。",
    },
    {
        "name": "get_article",
        "handler": tool_get_article,
        "schema": {"type": "object", "properties": {
            "article_id": {"type": "integer"}}, "required": ["article_id"]},
        "desc": "读文章全文(正文按段落编号)。改写前必须先调用它看清原文。",
    },
    {
        "name": "propose_rewrite",
        "handler": tool_propose_rewrite,
        "schema": {"type": "object", "properties": {
            "article_id": {"type": "integer"},
            "instruction": {"type": "string", "description": "用户原话里的修改要求"},
            "field": {"type": "string", "enum": ["body", "title", "lead", "quote", "cta"]}},
            "required": ["article_id", "instruction"]},
        "desc": "按指令改写文章,生成待确认提案(**不直接改库**)。用户说『第二段太长了改短』"
                "『语气再硬一点』时调用;调用后告诉用户去点「应用」。",
    },
    {
        "name": "set_writer_style",
        "handler": tool_set_writer_style,
        "schema": {"type": "object", "properties": {
            "persona": {"type": "string", "description": "写作人设。仅当用户明确要改人设时才填"},
            "stance": {"type": "string", "description": "看问题的立场/态度。仅当用户明确要改时才填"},
            "lens": {"type": "string", "description": "关注的角度/侧重点。仅当用户明确要改时才填"}},
            "required": []},
        "desc": "改写作人设/视角/关注点,**立即生效**。用户说『以后写得像个内行』"
                "『别老替厂商说话』时调用。"
                "⚠️ 只填用户明确点名的那一个维度,其余两个必须省略 —— "
                "只说立场就别动人设和关注点,不要顺手重写整份人设。",
    },
    {
        "name": "set_article_type",
        "handler": tool_set_article_type,
        "schema": {"type": "object", "properties": {
            "article_type": {"type": "string",
                             "enum": ["industry_judgment", "critical", "teardown", "forecast"]}},
            "required": ["article_type"]},
        "desc": "设默认论证姿态(行业判断/批判质疑/深度拆解/趋势预测),立即生效。",
    },
    {
        "name": "list_templates",
        "handler": tool_list_templates,
        "schema": {"type": "object", "properties": {}, "required": []},
        "desc": "列文章格式模板(只读)。用户问『有哪些格式』时用。",
    },
    {
        "name": "set_template",
        "handler": tool_set_template,
        "schema": {"type": "object", "properties": {
            "template_id": {"type": "string"}, "structure_id": {"type": "string"}},
            "required": []},
        "desc": "切换生成用模板/结构,立即生效。",
    },
    {
        "name": "get_config",
        "handler": tool_get_config,
        "schema": {"type": "object", "properties": {
            "keys": {"type": "array", "items": {"type": "string"},
                     "description": "要读的配置项**全名**,如 writer_persona / writer_stance / "
                                    "writer_lens / article_type / default_template。不要传简写。"}},
            "required": []},
        "desc": "读配置(只读)。用户问『现在用的是什么风格/格式』时用。",
    },
]

_BY_NAME: dict[str, dict] = {t["name"]: t for t in TOOLS}


def openai_specs() -> list[dict]:
    """给 LLM 的 tools 参数。"""
    return [{
        "type": "function",
        "function": {
            "name": t["name"],
            "description": t["desc"],
            "parameters": t["schema"],
        },
    } for t in TOOLS]


def dispatch(name: str, args: dict) -> dict:
    """执行一个工具调用。**任何异常都转成 ok=False**,让模型能读到原因并自己纠错。"""
    spec = _BY_NAME.get(name)
    if not spec:
        return {"ok": False, "error": f"没有这个工具: {name}",
                "available": list(_BY_NAME)}
    fn: Callable[..., dict] = spec["handler"]
    try:
        raw = args if isinstance(args, dict) else json.loads(args or "{}")
    except json.JSONDecodeError:
        raw = {}
    try:
        result = fn(**raw)
    except TypeError as e:
        return {"ok": False, "error": f"参数不对: {e}"}
    except Exception as e:  # noqa: BLE001
        logger.exception("工具执行失败: %s", name)
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    if not isinstance(result, dict):
        result = {"ok": True, "result": result}
    result.setdefault("ok", True)
    return result
