"""聊天窗口的回归测试:会话读写、工具调度、改写提案守卫、历史回放格式。

⚠️ 这里**不调真实 LLM** —— 那既慢又花钱,还会让 CI 依赖外部额度。
LLM 只在 agent.run 里被调用,所以只测它前后两端的纯逻辑;
真实对话用 `scripts/probe_model.py` + 手动验收覆盖。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.chat import agent, session, tools
from app.core import settings as settings_mod
from app.core.db import init_db


@pytest.fixture()
def chat_db(tmp_path: Path, monkeypatch):
    """把 data_dir 指到临时目录 —— chat 模块内部都走默认 connect(),只能这样隔离。"""
    init_db(tmp_path / "app.db")
    monkeypatch.setattr(settings_mod.settings, "data_dir", tmp_path)
    return tmp_path


# ---------------------------------------------------------------- 会话


def test_session_roundtrip(chat_db):
    sid = session.new_session("抓热点")
    session.append(sid, "user", "抓一下")
    session.append(sid, "tool", '{"fetched":52}', tool_name="fetch_hotspots",
                   tool_args={"limit": 5})
    session.append(sid, "assistant", "抓到 52 条")

    rows = session.messages(sid)
    assert [r["role"] for r in rows] == ["user", "tool", "assistant"]
    assert rows[1]["tool_name"] == "fetch_hotspots"
    assert rows[1]["tool_ok"] == 1
    # tool_args 传 dict 会被存成 JSON 字符串
    assert '"limit": 5' in rows[1]["tool_args"].replace('"limit":5', '"limit": 5')


def test_session_title_only_set_once(chat_db):
    """标题用第一句话命名,后续消息不能把它改掉 —— 否则下拉里的名字一直在跳。"""
    sid = session.new_session("")
    session.touch(sid, title="第一句话")
    session.touch(sid, title="第二句话")
    got = [s for s in session.list_sessions() if s["id"] == sid][0]
    assert got["title"] == "第一句话"


def test_delete_session_clears_messages_and_pending(chat_db):
    sid = session.new_session("要删的")
    session.append(sid, "user", "hi")
    session.create_pending(sid, 1, "body", "a", "b", "改")
    session.delete_session(sid)
    assert session.messages(sid) == []
    assert session.pending_list(sid) == []
    assert all(s["id"] != sid for s in session.list_sessions())


# ---------------------------------------------------------------- 工具调度


def test_dispatch_unknown_tool_returns_error_not_raise(chat_db):
    """模型编一个不存在的工具名时,要让它**读到**原因并自己改,不能让 500 冒到前端。"""
    res = tools.dispatch("no_such_tool", {})
    assert res["ok"] is False
    assert "no_such_tool" in res["error"]
    assert res["available"]


def test_dispatch_bad_args_returns_error(chat_db):
    res = tools.dispatch("get_article", {"wrong": 1})
    assert res["ok"] is False
    assert "参数" in res["error"]


def test_openai_specs_shape(chat_db):
    specs = tools.openai_specs()
    assert len(specs) == len(tools.TOOLS)
    for s in specs:
        assert s["type"] == "function"
        fn = s["function"]
        assert fn["name"] and fn["description"]
        assert fn["parameters"]["type"] == "object"
        # 每个工具的参数必须写明 required(否则模型容易漏参)
        assert "required" in fn["parameters"]


def test_get_config_accepts_shorthand(chat_db):
    """模型爱把 writer_stance 写成 stance。不认简写的话它会返回全 null,
    然后告诉用户"你没设置写作风格" —— 与事实相反(实测踩过)。"""
    res = tools.tool_get_config(["stance", "type"])
    assert res["ok"] is True
    assert "writer_stance" in res["config"]
    assert "article_type" in res["config"]


def test_get_config_reports_unknown_keys(chat_db):
    res = tools.tool_get_config(["foo_bar"])
    assert res["ok"] is True
    assert res["config"] == {}
    assert res["unknown_keys"] == ["foo_bar"]
    assert "writer_persona" in res["note"]


def test_busy_pipeline_is_refused(chat_db, monkeypatch):
    """pipeline_state 是全局单例、begin() 无防重入:两个长任务并发会把进度写乱,
    所以工具层必须先查 running 再执行。"""
    from app import pipeline_state as ps
    monkeypatch.setattr(ps, "snapshot", lambda: {"running": True, "stage": "generate"})
    res = tools._pipeline("fetch")
    assert res["ok"] is False
    assert res["busy"] is True
    assert "generate" in res["error"]


# ---------------------------------------------------------------- 改写提案


def test_pending_lifecycle(chat_db):
    sid = session.new_session("s")
    pid = session.create_pending(sid, 42, "body", "旧正文", "新正文", "改短")
    p = session.get_pending(pid)
    assert p["status"] == "pending"
    assert p["before_text"] == "旧正文"
    session.resolve_pending(pid, "applied")
    assert session.get_pending(pid)["status"] == "applied"
    assert session.pending_list(sid) == []


def test_rewrite_tool_never_writes_articles(chat_db, monkeypatch):
    """改写只能产出提案,绝不能碰 articles 表 —— 这是「人审发」在聊天里的落点。"""
    from app.review import service as review

    monkeypatch.setattr(review, "get_article",
                        lambda aid: {"id": aid, "title": "标题", "body": "第一段。\n\n第二段。",
                                     "status": "generated"})
    monkeypatch.setattr(agent, "rewrite_text",
                        lambda text, ins, title="": (text + "\n\n改写后的尾巴。", ""))

    wrote = {"n": 0}
    monkeypatch.setattr(review, "edit_article",
                        lambda *a, **k: wrote.__setitem__("n", wrote["n"] + 1))

    sid = session.new_session("改写")
    token = tools.CURRENT_SESSION.set(sid)
    try:
        res = tools.tool_propose_rewrite(7, "加一句结尾")
    finally:
        tools.CURRENT_SESSION.reset(token)

    assert res["ok"] is True
    assert res["pending_id"]
    assert wrote["n"] == 0, "改写提案阶段不允许写库"
    assert session.pending_list(sid)[0]["after_text"].endswith("改写后的尾巴。")


# ---------------------------------------------------------------- 历史回放


def test_history_replay_never_emits_tool_role(chat_db):
    """回放时 tool 行必须压成文字摘要。

    否则会拼出"有 tool 消息、却没有配对 tool_call_id"的非法序列,
    整个会话直接 400(OpenAI 兼容接口的硬约束)。
    """
    rows = [
        {"role": "user", "content": "抓一下"},
        {"role": "tool", "content": '{"fetched":52}', "tool_name": "fetch_hotspots", "tool_ok": 1},
        {"role": "assistant", "content": "抓到 52 条"},
    ]
    msgs = agent._history_to_messages(rows)
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert "fetch_hotspots" not in msgs[-1]["content"] or "抓取热点" in msgs[-1]["content"]
    assert "52" in msgs[-1]["content"]


def test_history_skips_empty_assistant(chat_db):
    rows = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "  "}]
    assert [m["role"] for m in agent._history_to_messages(rows)] == ["user"]


def test_summarize_result_trims_long_payload(chat_db):
    """工具结果进上下文前要瘦身,否则一篇正文就把上下文撑爆。"""
    big = {"ok": True, "paragraphs": [{"no": i, "text": "字" * 200} for i in range(60)]}
    out = agent._summarize_result("get_article", big)
    assert len(out) <= 3000


def test_summarize_result_keeps_error(chat_db):
    out = agent._summarize_result("fetch_hotspots",
                                  {"ok": False, "error": "RSS 全挂", "hint": "检查网络"})
    assert "RSS 全挂" in out
    assert "检查网络" in out
