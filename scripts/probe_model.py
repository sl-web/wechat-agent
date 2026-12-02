"""探测某个模型能不能承担「聊天窗口 + 工具调用」的活。

三项检查,缺一项都不能用:
1. 短对话      —— 链路通不通(额度/模型名/端点)
2. 工具调用    —— 会不会返回 tool_calls(聊天窗口能不能真触发功能)
3. 长生成      —— 能不能一口气写完一篇(2000 tokens 上限下是否 403)

用法:
    python scripts/probe_model.py qwen3.6-flash qwen-plus
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openai import OpenAI  # noqa: E402

from app.core.settings import settings  # noqa: E402

TOOLS = [{
    "type": "function",
    "function": {
        "name": "fetch_hotspots",
        "description": "立刻抓取最新的 AI/科技热点新闻",
        "parameters": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "description": "最多抓多少条"}},
            "required": [],
        },
    },
}]


def _client() -> OpenAI:
    return OpenAI(base_url=settings.llm_base_url, api_key=settings.llm_api_key,
                  timeout=120, max_retries=0)


def probe(model: str) -> dict:
    c = _client()
    out: dict = {"model": model}

    # 1) 短对话
    t0 = time.time()
    try:
        r = c.chat.completions.create(
            model=model, messages=[{"role": "user", "content": "只回两个字:收到"}],
            temperature=0, max_tokens=20,
        )
        out["chat"] = (r.choices[0].message.content or "").strip()[:20]
        out["chat_s"] = round(time.time() - t0, 1)
    except Exception as e:  # noqa: BLE001
        out["chat"] = f"FAIL {type(e).__name__}: {str(e)[:120]}"
        out["chat_s"] = round(time.time() - t0, 1)
        return out

    # 2) 工具调用(这是聊天窗口的命门)
    t0 = time.time()
    try:
        r = c.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "帮我抓一下最新的 AI 热点"}],
            tools=TOOLS, tool_choice="auto", temperature=0, max_tokens=200,
        )
        m = r.choices[0].message
        calls = getattr(m, "tool_calls", None) or []
        if calls:
            fn = calls[0].function
            out["tools"] = f"OK {fn.name}({fn.arguments[:60]})"
        else:
            out["tools"] = f"未返回 tool_calls,只回了文本:{repr((m.content or '')[:80])}"
        out["tools_s"] = round(time.time() - t0, 1)
    except Exception as e:  # noqa: BLE001
        out["tools"] = f"FAIL {type(e).__name__}: {str(e)[:120]}"
        out["tools_s"] = round(time.time() - t0, 1)

    # 3) 长生成(历史上免费额度就是在这挂的)
    t0 = time.time()
    try:
        r = c.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "用 400 字介绍一下当前 AI 芯片的产业格局"}],
            temperature=0.7, max_tokens=800,
        )
        txt = r.choices[0].message.content or ""
        out["long"] = f"OK {len(txt)} 字"
        out["long_s"] = round(time.time() - t0, 1)
    except Exception as e:  # noqa: BLE001
        out["long"] = f"FAIL {type(e).__name__}: {str(e)[:120]}"
        out["long_s"] = round(time.time() - t0, 1)
    return out


def main() -> int:
    models = sys.argv[1:] or [settings.llm_model]
    results = [probe(m) for m in models]
    for r in results:
        print(f"\n=== {r['model']}")
        for k in ("chat", "tools", "long"):
            if k in r:
                print(f"  {k:<5} {r[k]}   ({r.get(k + '_s', '?')}s)")
    ok = [r["model"] for r in results
          if str(r.get("tools", "")).startswith("OK") and str(r.get("long", "")).startswith("OK")]
    print(f"\n可用(工具+长生成): {ok or '无'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
