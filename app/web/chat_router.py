"""聊天窗口的 HTTP 接口。

设计要点
- `/send` 是**同步**的:抓取/分析/生成都在里面跑完再返回,因为 agent 需要结果才能决定下一步。
  前端因此不设短超时(生成最慢 150s),并在等待时显示"正在做什么"。
- 改写走两步:`send` 只产出 pending 提案,`/apply` 才写库。
  ⚠️ 中间隔着人的一次点击 —— 这是「人审发」铁律在聊天里的落点。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.chat import agent as chat_agent
from app.chat import session as chat_session
from app.core.logger import get_logger

logger = get_logger("chat.api")

router = APIRouter()

# 已发布/已回流的文章不接受聊天改写 —— 改了线上就变了
_LOCKED_STATUS = ("published", "backfilled")


@router.get("/sessions")
def api_sessions() -> dict:
    return {"sessions": chat_session.list_sessions()}


@router.post("/sessions")
def api_new_session(payload: dict = {}) -> dict:
    sid = chat_session.new_session((payload or {}).get("title") or "")
    return {"ok": True, "session_id": sid}


@router.delete("/sessions/{sid}")
def api_delete_session(sid: str) -> dict:
    chat_session.delete_session(sid)
    return {"ok": True}


@router.get("/messages")
def api_messages(session_id: str, limit: int = 100) -> dict:
    rows = chat_session.messages(session_id, limit=max(1, min(limit, 300)))
    return {"session_id": session_id, "messages": rows,
            "pending": chat_session.pending_list(session_id)}


@router.post("/send")
def api_send(payload: dict = {}) -> dict:
    """发一句话。没有 session_id 就新开一个。"""
    body = payload or {}
    text = str(body.get("message") or "").strip()
    if not text:
        raise HTTPException(400, "message 不能为空")
    sid = str(body.get("session_id") or "").strip() or chat_session.new_session(text[:24])
    try:
        out = chat_agent.run(sid, text)
    except Exception as e:  # noqa: BLE001
        logger.exception("聊天处理失败")
        # 失败也要落一条 assistant 消息,否则用户刷新后看不到"这句话失败过"
        msg = f"处理失败:{type(e).__name__}: {e}"
        chat_session.append(sid, "assistant", msg)
        return {"session_id": sid, "reply": msg, "tool_calls": [], "ok": False}
    return {"session_id": sid, "ok": True, **out}


@router.get("/pending")
def api_pending(session_id: str) -> dict:
    return {"pending": chat_session.pending_list(session_id)}


@router.post("/apply")
def api_apply(payload: dict = {}) -> dict:
    """应用一条改写提案 —— 这一步才真正写 articles 表。"""
    from app.review.service import edit_article, get_article

    body = payload or {}
    pid = body.get("pending_id")
    if not pid:
        raise HTTPException(400, "缺少 pending_id")
    p = chat_session.get_pending(int(pid))
    if not p:
        raise HTTPException(404, f"提案不存在: {pid}")
    if p.get("status") != "pending":
        raise HTTPException(400, f"这条提案已经处理过({p.get('status')})")

    art = get_article(int(p["article_id"]))
    if not art:
        raise HTTPException(404, f"文章不存在: {p['article_id']}")
    if str(art.get("status")) in _LOCKED_STATUS:
        raise HTTPException(
            400,
            f"这篇文章已是「{art.get('status')}」,聊天里不再改它 —— "
            "已发布的内容改了就与线上不一致,请到文章库手动处理。",
        )

    try:
        edit_article(int(p["article_id"]), {p["field"]: p["after_text"]})
    except Exception as e:  # noqa: BLE001
        logger.exception("应用改写失败")
        raise HTTPException(400, f"写入失败: {e}") from e

    chat_session.resolve_pending(int(pid), "applied")
    chat_session.append(p["session_id"], "assistant",
                        f"已应用改写:文章 #{p['article_id']} 的 {p['field']} 已更新,"
                        f"状态回到「待审核」。请到「人工审核」再看一遍。")
    return {"ok": True, "article_id": p["article_id"], "field": p["field"],
            "status": "edited"}


@router.post("/discard")
def api_discard(payload: dict = {}) -> dict:
    body = payload or {}
    pid = body.get("pending_id")
    if not pid:
        raise HTTPException(400, "缺少 pending_id")
    p = chat_session.get_pending(int(pid))
    if not p:
        raise HTTPException(404, f"提案不存在: {pid}")
    if p.get("status") != "pending":
        raise HTTPException(400, f"这条提案已经处理过({p.get('status')})")
    chat_session.resolve_pending(int(pid), "discarded")
    return {"ok": True, "pending_id": int(pid), "status": "discarded"}
