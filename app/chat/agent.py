"""聊天 Agent 编排循环:自然语言 → 工具调用 → 结果回灌 → 再决定。

三条硬约束(都是踩出来的,别改回去)
1. **消息序列必须合法**:OpenAI 兼容接口要求每个 `tool_call_id` 都有对应的 tool 响应。
   所以一轮里"带 tool_calls 的 assistant 消息"和"tool 结果消息"必须成对进同一个请求。
   重启后回放历史时**不还原 tool_calls 结构** —— 改写成一行文字摘要,
   否则会拼出"有调用没有响应"的非法序列,整段对话直接 400。
2. **长任务串行**:pipeline_state 是全局单例,`begin()` 没有防重入。
   两个长任务并发会把进度条写乱,所以工具层会先查 running 再执行(见 tools._pipeline)。
3. **改写不落库**:只产出待确认提案。`review.edit_article` 是全量覆盖、无版本,
   聊天里一句"改短点"就把好句子洗掉,是不可接受的。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from app.chat import session as chat_session
from app.chat import tools as chat_tools
from app.core.config import get_all_config
from app.core.logger import get_logger
from app.generator.llm import LLMClient, LLMError

logger = get_logger("chat.agent")

MAX_ROUNDS = 6          # 工具调用最多来回几轮,防止模型原地打转
HISTORY_LIMIT = 30      # 回放多少条历史消息(太多会挤占生成本身的 token)

# 工具名 → 给用户看的中文短标签(前端展示用)
TOOL_LABEL = {
    "fetch_hotspots": "抓取热点",
    "analyze_hotspots": "分析热点",
    "get_report": "读分析报告",
    "plan_theses": "出候选论点",
    "generate_article": "生成文章",
    "list_articles": "查文章库",
    "get_article": "读文章",
    "propose_rewrite": "生成改写提案",
    "set_writer_style": "改写作风格",
    "set_article_type": "改论证姿态",
    "list_templates": "看模板",
    "set_template": "换格式模板",
    "get_config": "读配置",
}


def _system_prompt() -> str:
    cfg = get_all_config() or {}
    today = datetime.now().strftime("%Y-%m-%d %A")
    type_labels = {
        "industry_judgment": "行业判断型",
        "critical": "批判质疑型",
        "teardown": "深度拆解型",
        "forecast": "趋势预测型",
    }
    cur_type = type_labels.get(str(cfg.get("article_type") or ""), cfg.get("article_type"))
    return f"""你是公众号「光盛之路」(科技 / AI 方向)的内容助手,替运营者孙立操作这套系统。

今天是 {today}。
当前配置:论证姿态=「{cur_type}」;格式模板={cfg.get('default_template')}(结构 {cfg.get('default_structure')})。
写作人设:{(cfg.get('writer_persona') or '')[:80]}

【最重要的一条铁律】
你只能做到"草稿"。**绝不声称已经发布、已经群发**。任何写操作结束后要明确告诉用户
"文章在待审核里,需要你去审"。发表永远由人来做。

【怎么干活】
- 先查再答。不知道有哪些素材、文章 id、当前配置,就调工具查,不要猜。
- 需要多步就一步步来:抓取 → 分析 → 看报告选素材 → 出论点 → 生成。
  每步拿到结果再决定下一步,不要一次盲目调多个工具。
- 长任务耗时要说在前面(生成 20~150 秒),并在开始前用一句话说明你要做什么。
- 写完一篇文章,主动给:文章 id、标题、字数,以及"下一步可以让我改哪段"。

【关于改写】
- 用 propose_rewrite,它会生成待确认提案,**不会直接改库**。
- 出提案后必须告诉用户:去界面上点「应用」才会真正写入。
- 用户说"直接改"也不要绕过这一步。

【不要做的事】
- 不要编造数字。没从工具结果里看到的数字,不要写进回答或论点里。
- 不要一次调超过 3 个工具;不要在没拿到 topic_ids 的情况下去 generate_article。
- **改配置只改用户点名的那一项**:用户说"别替厂商说话"就只改 stance,
  不要顺手重写 persona / lens —— 那些人设是你编的套话,换掉一次就再也找不回来了。
- 回答用中文,简洁直给,不要客套。列表能用就用列表。"""


def _history_to_messages(rows: list[dict]) -> list[dict]:
    """把库里的消息还原成 LLM 能吃的 messages。

    ⚠️ `role='tool'` 的行**不还原成 tool 消息**(那需要配对的 tool_call_id),
    而是压成一行 assistant 侧摘要 —— 让模型知道"上次查过什么、结果如何",
    又不会拼出非法序列。
    """
    out: list[dict] = []
    tool_notes: list[str] = []
    for r in rows:
        role = r.get("role")
        if role == "tool":
            label = TOOL_LABEL.get(r.get("tool_name") or "", r.get("tool_name") or "工具")
            ok = "成功" if r.get("tool_ok") else "失败"
            body = (r.get("content") or "").strip().replace("\n", " ")[:200]
            tool_notes.append(f"[已调用 {label}({ok}):{body}]")
            continue
        if role not in ("user", "assistant"):
            continue
        content = (r.get("content") or "").strip()
        if not content:
            continue
        if tool_notes and role == "assistant":
            content = " ".join(tool_notes) + "\n" + content
            tool_notes = []
        out.append({"role": role, "content": content})
    if tool_notes:
        out.append({"role": "assistant", "content": " ".join(tool_notes)})
    return out


def _summarize_result(name: str, result: dict) -> str:
    """给模型看的工具结果摘要。

    直接 json.dumps 整个结果会把文章全文、几十条热点塞进上下文,
    既贵又容易让模型跑题;这里按工具挑关键字段。
    """
    if not isinstance(result, dict):
        return str(result)[:500]
    if not result.get("ok"):
        return json.dumps({k: result.get(k) for k in ("error", "hint", "busy", "choices")
                           if result.get(k) is not None}, ensure_ascii=False)[:400]

    keep = {
        "fetch_hotspots": ("fetched", "duplicated", "sources"),
        "analyze_hotspots": ("scored", "clusters"),
        "get_report": ("range_label", "source_count", "total_topics", "multi_article",
                       "topics", "empty_reason"),
        "plan_theses": ("cluster_topic", "theses", "recommended_type", "tensions"),
        "generate_article": ("article_id", "article_title"),
        "list_articles": ("range_label", "total", "status_counts", "rows"),
        "get_article": ("id", "title", "status", "word_count", "thesis", "article_type",
                        "paragraphs"),
        "propose_rewrite": ("pending_id", "article_id", "field", "note", "preview"),
        "set_writer_style": ("changed", "note"),
        "set_article_type": ("article_type", "note"),
        "list_templates": ("default_template", "default_structure", "templates"),
        "set_template": ("template_id", "structure_id", "note"),
        "get_config": ("config",),
    }.get(name)

    data = {k: result[k] for k in (keep or ()) if k in result} if keep else result
    text = json.dumps(data, ensure_ascii=False, default=str)
    # 段落全文特别长:单条压到 600 字,避免一轮把上下文撑爆
    return text[:3000]


def _call(client: LLMClient, msgs: list[dict], specs: list[dict]) -> Any:
    return client.chat_message(
        msgs, tools=specs, tool_choice="auto", temperature=0.3, max_tokens=900
    )


def _tc_to_dict(tc: Any) -> dict:
    return {
        "id": getattr(tc, "id", "") or "",
        "name": getattr(getattr(tc, "function", None), "name", "") or "",
        "arguments": getattr(getattr(tc, "function", None), "arguments", "") or "{}",
    }


def run(session_id: str, text: str) -> dict:
    """跑一轮对话。返回 {reply, tool_calls, pending}。"""
    # ⚠️ 用户消息必须**先落库再读历史**:否则本轮都还好(下面会补进 msgs),
    # 但下一轮从库里回放时就没有这句话 —— 模型只看到自己的回复,多轮直接失忆;
    # 前端 send 之后会重新拉历史,也会把用户气泡覆盖掉(实测:发完消息界面上自己那句话说没了)。
    chat_session.append(session_id, "user", text)
    chat_session.touch(session_id, title=(text or "").strip()[:24])
    # 工具 handler 内部(如 propose_rewrite)需要知道当前会话,用 ContextVar 传下去
    chat_tools.CURRENT_SESSION.set(session_id)
    rows = chat_session.messages(session_id, limit=HISTORY_LIMIT)
    msgs: list[dict] = [{"role": "system", "content": _system_prompt()}]
    msgs.extend(_history_to_messages(rows))
    if not msgs or msgs[-1].get("role") != "user":
        msgs.append({"role": "user", "content": text})

    specs = chat_tools.openai_specs()
    client = LLMClient()
    trace: list[dict] = []
    reply = ""

    for _round in range(MAX_ROUNDS):
        try:
            msg = _call(client, msgs, specs)
        except LLMError as e:
            reply = f"模型调用失败:{e}。检查 .env 里的模型名与额度,或到「控制面板」看配置。"
            chat_session.append(session_id, "assistant", reply)
            return {"reply": reply, "tool_calls": trace, "pending": []}

        calls = [_tc_to_dict(tc) for tc in (getattr(msg, "tool_calls", None) or [])]
        content = (getattr(msg, "content", "") or "").strip()

        if not calls:
            reply = content or "(模型没有返回内容)"
            break

        # 把 assistant 的 tool_calls 原样回灌 —— 少了这段,下一轮会被判"消息序列非法"
        msgs.append({
            "role": "assistant",
            "content": content,
            "tool_calls": [{
                "id": c["id"], "type": "function",
                "function": {"name": c["name"], "arguments": c["arguments"]},
            } for c in calls],
        })

        for c in calls:
            try:
                args = json.loads(c["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {}
            result = chat_tools.dispatch(c["name"], args)
            trace.append({
                "name": c["name"],
                "label": TOOL_LABEL.get(c["name"], c["name"]),
                "args": args,
                "ok": bool(result.get("ok")),
                "summary": _summarize_result(c["name"], result)[:1200],
            })
            chat_session.append(session_id, "tool", _summarize_result(c["name"], result),
                                tool_name=c["name"], tool_args=args,
                                tool_ok=bool(result.get("ok")))
            msgs.append({
                "role": "tool",
                "tool_call_id": c["id"],
                "content": _summarize_result(c["name"], result),
            })
    else:
        reply = (f"这一步用了 {MAX_ROUNDS} 轮工具调用还没收敛,先停在这里。"
                 "把需求拆小一点再问我(比如先说清要哪几条素材)。")

    chat_session.append(session_id, "assistant", reply)
    pend = chat_session.pending_list(session_id)
    return {"reply": reply, "tool_calls": trace, "pending": pend}

# ---------------------------------------------------------------- 改写


_REWRITE_SYSTEM = """你是中文科技媒体的资深编辑,按指令修改文章正文。

规则:
- 只输出**修改后的完整正文**,不要任何解释、不要前后缀、不要 ``` 代码块。
- 保持 Markdown 结构(`## 小标题` 原样保留、顺序不变),段落数尽量不变。
- 不许新增原文没有的数字、人名、机构名或引用。事实只能来自原文。
- 指令没提到的地方**原样保留**,不要顺手润色。
- 正文语言与原文一致(中文)。"""


def rewrite_text(text: str, instruction: str, title: str = "") -> tuple[str, str]:
    """按指令改写一段正文。返回 (新文本, 错误信息)。"""
    if not (text or "").strip():
        return "", "原文为空"
    prompt = f"文章标题:{title or '(无)'}\n\n修改要求:{instruction}\n\n原文:\n{text}"
    try:
        out = LLMClient(temperature=0.45).generate(_REWRITE_SYSTEM, prompt, max_tokens=2600)
    except LLMError as e:
        return "", str(e)
    out = (out or "").strip()
    out = re.sub(r"^```[a-zA-Z]*\s*", "", out)
    out = re.sub(r"\s*```$", "", out).strip()
    if len(out) < max(40, len(text) * 0.4):
        return "", "模型返回的正文过短(可能没理解指令),已放弃本次改写。换个说法再试。"
    return out, ""
