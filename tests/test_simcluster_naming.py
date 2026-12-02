"""聚类命名(`_tidy` / `_name_cluster`)的回归测试。

这层原来完全没有测试,结果三类毛病一路漏到界面上:
① 名字尾巴挂着分隔符(「字节跳动 ·」「Google ·」);
② 单字「称」被当体裁词,把「消息称通芯智能…」截成「消息」;
③ 三字碎片被拼进名字(「通芯智能 · 院孵化」)。
每一条都在真库上出现过,所以单独盯住。
"""
from __future__ import annotations

import pytest

from app.analyzer.simcluster import (
    _is_head_at_boundary,
    _tidy,
    cluster_by_similarity,
)


@pytest.mark.parametrize("raw, want", [
    ("字节跳动 ·", "字节跳动"),
    ("Google ·", "Google"),
    ("英伟达 丨", "英伟达"),
    ("上海交警启用摄像头查处“", "上海交警启用摄像头查处"),
    ("独家丨OpenAI 发布新模型", "OpenAI"),
    # 套话后面没有分隔符 —— 只去掉套话,保留主体
    ("消息称通芯智能已完成数亿元融资", "通芯智能"),
])
def test_tidy_strips_junk(raw, want):
    assert _tidy(raw) == want


def test_tidy_keeps_balanced_quotes():
    """成对的引号不能因为截断少一半(「…到“一脑多手」这种)。"""
    out = _tidy("“一脑多机”到“一脑多手”")
    assert out.count("“") == out.count("”")


def test_balanced_short_label_untouched():
    assert _tidy("百度李彦宏") == "百度李彦宏"
    assert _tidy("AMD 收购 · 苏姿丰") == "AMD 收购 · 苏姿丰"


def test_head_at_boundary_rejects_interior_fragment():
    titles = ["通芯智能研究院孵化器落地成都", "通芯智能研究院孵化器完成新一轮融资"]
    assert not _is_head_at_boundary("院孵化", titles)
    assert _is_head_at_boundary("通芯智能", titles)


def _item(i: int, title: str, **kw) -> dict:
    base = {
        "id": i,
        "title": title,
        "summary": kw.get("summary", title),
        "heat_score": kw.get("heat_score", 50.0),
        "fetch_date": kw.get("fetch_date", "2026-11-12"),
        "source": kw.get("source", "rss"),
        "url": f"https://example.com/{i}",
    }
    return base


def test_same_event_is_clustered_and_named_cleanly():
    """三条讲同一件事的报道要聚成一簇,且名字不带尾巴、不带套话。"""
    items = [
        _item(1, "百度李彦宏警告 AI 泡沫风险:上层应用落地不及预期"),
        _item(2, "百度李彦宏:AI 泡沫确实存在,应用落地成效不足"),
        _item(3, "消息称百度李彦宏在大会上再谈 AI 泡沫"),
        _item(4, "某地新开一家咖啡馆,店主称生意不错"),
        _item(5, "国产大飞机完成新一轮试飞"),
    ]
    clusters = cluster_by_similarity(items)
    multi = [c for c in clusters if c["count"] >= 2]
    assert multi, "同一事件的三条报道没有被聚到一起"
    name = multi[0]["topic"]
    assert "李彦宏" in name
    assert not name.endswith(("·", "丨", ":", "：", "、", "，")), name
    assert not name.startswith("消息称"), name


def test_no_topic_name_has_dangling_punctuation():
    """整份报告扫一遍:任何主题名都不该以分隔符收尾。"""
    items = [_item(i, t) for i, t in enumerate([
        "字节跳动发布音频创作模型 Seed Audio",
        "字节跳动上线音频创作模型,支持哼唱转编曲",
        "英伟达推出新一代机器人开发套件",
        "英伟达发布机器人开发套件,旨在帮开发者省时",
        "Google 推出面向企业的 AI 搜索",
        "Google 发布企业版 AI 搜索工具",
    ], start=1)]
    clusters = cluster_by_similarity(items)
    bad = [c["topic"] for c in clusters
           if c["topic"] and c["topic"][-1] in " 丨|:：、，·-—"]
    assert bad == [], bad
