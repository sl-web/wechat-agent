"""聊天会话存储(侧边栏「对话」页与全局抽屉共用同一份记录)。

为什么落库而不是只放内存:
- 刷新/重启后多轮对话要能接上,否则用户刚说"就按这个改",页面一刷全丢;
- 事后要能回答"这篇文章是哪轮对话、按什么指令生成的" —— 消息表就是操作日志。
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime

from app.core.db import connect


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def new_session(title: str = "") -> str:
    sid = uuid.uuid4().hex[:16]
    conn = connect()
    try:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, created_at, updated_at) VALUES (?,?,?,?)",
            (sid, (title or "")[:60], _now(), _now()),
        )
        conn.commit()
        return sid
    finally:
        conn.close()


def list_sessions(limit: int = 30) -> list[dict]:
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT id, title, created_at, updated_at FROM chat_sessions "
            "ORDER BY updated_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def touch(session_id: str, title: str = "") -> None:
    """更新会话时间戳;标题只在**还没有**标题时才写入(不覆盖用户熟悉的名字)。"""
    conn = connect()
    try:
        if title:
            conn.execute(
                "UPDATE chat_sessions SET updated_at=?, "
                "title=CASE WHEN COALESCE(title,'')='' THEN ? ELSE title END WHERE id=?",
                (_now(), title[:60], session_id),
            )
        else:
            conn.execute("UPDATE chat_sessions SET updated_at=? WHERE id=?", (_now(), session_id))
        conn.commit()
    finally:
        conn.close()


def delete_session(session_id: str) -> None:
    conn = connect()
    try:
        conn.execute("DELETE FROM chat_messages WHERE session_id=?", (session_id,))
        conn.execute("DELETE FROM chat_pending WHERE session_id=?", (session_id,))
        conn.execute("DELETE FROM chat_sessions WHERE id=?", (session_id,))
        conn.commit()
    finally:
        conn.close()


def append(session_id: str, role: str, content: str, tool_name: str = "",
           tool_args: object = "", tool_ok: bool = True) -> int:
    """追加一条消息。tool_args 传 dict 会自动存成 JSON 字符串。"""
    args = tool_args if isinstance(tool_args, str) else json.dumps(
        tool_args or {}, ensure_ascii=False
    )
    conn = connect()
    try:
        cur = conn.execute(
            "INSERT INTO chat_messages (session_id, role, content, tool_name, tool_args, tool_ok, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (session_id, role, content or "", tool_name or "", args, 1 if tool_ok else 0, _now()),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def messages(session_id: str, limit: int = 200) -> list[dict]:
    """按时间正序返回(取最近 limit 条再翻转,避免超长会话拖慢渲染)。"""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT * FROM chat_messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]
    finally:
        conn.close()


# ---------------------------------------------------------------- 待确认提案


def create_pending(session_id: str, article_id: int, field: str, before: str,
                   after: str, instruction: str = "") -> int:
    conn = connect()
    try:
        cur = conn.execute(
            "INSERT INTO chat_pending (session_id, article_id, field, before_text, after_text, "
            "instruction, status, created_at) VALUES (?,?,?,?,?,?,'pending',?)",
            (session_id, article_id, field, before, after, instruction, _now()),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def get_pending(pid: int) -> dict | None:
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM chat_pending WHERE id=?", (pid,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def pending_list(session_id: str, status: str = "pending") -> list[dict]:
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT * FROM chat_pending WHERE session_id=? AND status=? ORDER BY id DESC",
            (session_id, status),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def resolve_pending(pid: int, status: str) -> None:
    conn = connect()
    try:
        conn.execute(
            "UPDATE chat_pending SET status=?, resolved_at=? WHERE id=?", (status, _now(), pid)
        )
        conn.commit()
    finally:
        conn.close()
