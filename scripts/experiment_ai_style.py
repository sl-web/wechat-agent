"""P0 对照实验:同一篇素材,只改一个变量,看到底哪项对"机器味"有效。

为什么必须先做这个
------------------
改整条生成流水线是几天的工作,但"到底哪一项有效"两小时就能量出来。
不先量,后面只能靠"感觉好像好一点"验收,容易在错误的阈值上继续加码,
最后变成"为了分数而写作"——那反而是新的机器味。

四组(同一素材 / 同一模板 / 同一天):
    A  现状(基线)
    B  只重写排版规则(去掉段落等长 + 每节必加粗)
    C  只注入"事实清单"(先提炼素材里的事实,再写)
    D  只换模型(qwen3.7-flash → qwen-plus)

用法:
    python scripts/experiment_ai_style.py --article 72
    python scripts/experiment_ai_style.py --article 72 --only A,B,D
    python scripts/experiment_ai_style.py --article 72 --reuse   # 复用已有结果,不重复烧钱

⚠️ 会真实调用 LLM(每组一次,约 20~60 秒)。结果落在 data/logs/exp_aistyle/。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.db import connect  # noqa: E402
from app.generator import aistyle  # noqa: E402
from app.generator.llm import LLMClient  # noqa: E402
from app.generator.prompt import (  # noqa: E402
    LAYOUT_EXAMPLE,
    LAYOUT_RULES,
    assemble_prompt,
)
from app.generator.service import _parse_llm_output  # noqa: E402

OUT_DIR = ROOT / "data" / "logs" / "exp_aistyle"
TEMPLATE_ID = "tpl_ai_news_v1"
STRUCTURE_ID = "s3"          # 日常默认结构,且会跑反综述护栏


# ------------------------------------------------------------
# B 组:新版排版规则
# ------------------------------------------------------------
NEW_LAYOUT = """
【正文排版规范(body 字段内部必须遵守)】
你的 body 会被直接转成公众号图文。手机上读者扫一眼就决定要不要看下去。

1. **每个小节必须以 `## ` 开头**,写在独立一行。
   ⚠️ 绝对不要把 `①` `②` `一、` `1.` 这类序号当成段落开头写在正文里。
2. **段落长度必须交错**:允许一段只有一句话(10~20 字),也允许一段写到 180 字。
   相邻两段的长度不要接近 —— 全篇段落长度整齐,是最容易被看出来是机器写的。
3. **每个小节里至少有一处 `**加粗**`**,加粗的是判断句或关键数字,不是普通名词。
4. 需要并列列举时,用 `- ` 开头的无序列表。
5. **不要**写文章大标题(不要用 `#`),标题由 title 字段负责。
6. JSON 字符串里换行请写 `\\n`,确保 `##` 前有空行。
"""

# 示例必须一起换 —— 光改规则、示例还是等长两行,模型会照着示例写
NEW_EXAMPLE = """
【body 正误对照】
✗ 错误(每段长度都差不多,读起来像一份报告)
   ## ①计费规则暴露成本焦虑
   语音产品负责人明确,语音模式将问题转交底层文本模型时,均按一条消息计费。
   **把重模型调用严格按条计价,本质是给算力装一道阀门。**

✓ 正确(长短交错,短句单独成段)
   ## ①计费规则暴露成本焦虑

   一条消息,一次计费。

   语音产品负责人把这条规则讲得很直白:语音模式把问题转交底层文本模型时,同样算作一条消息。
   按条计价这件事本身不新鲜,新鲜的是它出现在语音入口上 —— 语音的交互次数远高于打字,
   按条算等于把"多问几句"直接标了价。**这不是定价策略,是给算力装阀门。**

   ## ②套餐分层对应算力配给
   公开规则显示,Go 套餐只给最长 3 小时,Pro 套餐才开放完整模型调用。
"""


# ------------------------------------------------------------
# B2 组:同时改「模板 body 描述」+「排版规则」
#   B 组只改排版规则,四组产出的小节数仍然全是 4 —— 因为"分 4 个小节"
#   写在模板的 body desc 里,压根不在 LAYOUT_RULES 里。
# ------------------------------------------------------------
OLD_BODY_DESC_RE = re.compile(
    r"正文 1200~1800 字,分 4 个小节.*?每节至少一处 \*\*加粗\*\* 的判断句", re.S)

NEW_BODY_DESC = (
    "正文 1200~1800 字,组织成 3~5 个小节(节数由内容决定,不要为了凑数拆节,"
    "也不要把两件事塞进同一节)。每一节先给出判断,再引用素材中的具体事实或数字支撑;"
    "至少要有一节正面写出主流看法或反方观点,并说明你为什么不同意;"
    "结尾一节落在「会怎样、什么条件下会变」。"
    "**每个小节必须用 ## 起头并独占一行,不要把 ①②③ 这类序号写在段落开头**;"
    "每节至少一处 **加粗** 的判断句。"
    "**段落长度必须有明显落差**:至少有一段只有一句话(10~20 字),"
    "至少有一段写到 150 字以上;不要出现连续三段长度接近的情况。"
)


# ------------------------------------------------------------
# C 组:事实清单
# ------------------------------------------------------------
FACTS_SYS = """你是资料整理员。从下面的素材里提取所有**可验证的具体事实**。

只输出一个 JSON 对象,格式:
{"facts":[{"type":"number|entity|time|quote","text":"一句陈述","verbatim":"从素材里原样摘的10~30字","source":"m0"}],
 "gaps":["这篇还缺什么信息"]}

硬要求:
- 每条的 `verbatim` 必须是从素材里**原样复制**的连续片段,不要改写、不要概括;
- 素材里没有的一律不写;找不到就少给,不要凑数;
- `source` 填素材编号(主选题填 m0,相关报道填 m1、m2…);
- `gaps` 写这篇还缺哪些关键信息(定价、时间、第三方数据等),用来告诉写作环节"这些别编"。"""


def _facts_block(material: str, model: str | None = None) -> tuple[str, dict]:
    """提炼事实并转成 prompt 段。失败就返回空串(= 完全降级回现状)。"""
    llm = LLMClient(model=model) if model else LLMClient()
    try:
        raw = llm.generate(FACTS_SYS, material, temperature=0.3, max_tokens=2000)
        obj = _extract_json(raw)
        facts = [f for f in (obj.get("facts") or []) if isinstance(f, dict) and f.get("text")]
        gaps = [g for g in (obj.get("gaps") or []) if isinstance(g, str)]
    except Exception as exc:  # noqa: BLE001
        return "", {"error": str(exc)[:200], "facts": 0}

    if not facts:
        return "", {"error": "没有提取到事实", "facts": 0}

    lines = [f"【可用事实清单(共 {len(facts)} 条,只能使用这些事实)】"]
    for f in facts[:40]:
        tag = f.get("type") or "fact"
        src = f.get("source") or ""
        lines.append(f"- [{tag}] {f.get('text')}" + (f"(素材 {src})" if src else ""))
    if gaps:
        lines.append("")
        lines.append("【素材缺口(这些点素材里没有,不要编;可以整段不写)】")
        for g in gaps[:8]:
            lines.append(f"- {g}")
    lines.append("")
    lines.append("【写作纪律】正文里每个数字都必须来自上面清单;判断必须挂在某条事实上。")
    return "\n".join(lines), {"facts": len(facts), "gaps": len(gaps)}


def _extract_json(text: str) -> dict:
    t = (text or "").strip()
    if t.startswith("```"):
        t = "\n".join(ln for ln in t.splitlines() if not ln.strip().startswith("```"))
    try:
        return json.loads(t)
    except Exception:  # noqa: BLE001
        i, j = t.find("{"), t.rfind("}")
        if i >= 0 and j > i:
            return json.loads(t[i:j + 1])
        raise


def _inject_facts(sys_p: str, block: str) -> str:
    """把事实清单插在【事实性硬约束】之前 —— 先给事实,再给红线。"""
    if not block:
        return sys_p
    marker = "【事实性硬约束"
    idx = sys_p.find(marker)
    return sys_p[:idx] + block + "\n\n" + sys_p[idx:] if idx > 0 else sys_p + "\n\n" + block


# ------------------------------------------------------------
def load_case(article_id: int) -> tuple[dict, str, dict]:
    conn = connect()
    try:
        row = conn.execute(
            "SELECT id, topic_id, source_refs FROM articles WHERE id=?", (article_id,)
        ).fetchone()
        if not row:
            raise SystemExit(f"文章 #{article_id} 不存在")
        refs = json.loads(row["source_refs"] or "{}")
        topic = refs.get("main_topic") or {}
        if not topic.get("title"):
            hot = conn.execute("SELECT * FROM hot_topics WHERE id=?",
                               (row["topic_id"],)).fetchone()
            topic = dict(hot) if hot else {}
        material = refs.get("material") or ""
        if not material:
            raise SystemExit(f"文章 #{article_id} 的溯源里没有 material,换一篇")
        return topic, material, refs
    finally:
        conn.close()


def run_group(name: str, sys_p: str, usr_p: str, model: str | None,
              reuse: bool) -> dict:
    path = OUT_DIR / f"{name}.json"
    if reuse and path.exists():
        print(f"  [{name}] 复用已有结果")
        return json.loads(path.read_text(encoding="utf-8"))

    llm = LLMClient(model=model) if model else LLMClient()
    print(f"  [{name}] 生成中(model={model or '默认'})…", flush=True)
    t0 = time.time()
    try:
        raw = llm.generate(sys_p, usr_p, temperature=0.85, max_tokens=4000)
        result = _parse_llm_output(raw)
        err = ""
    except Exception as exc:  # noqa: BLE001
        raw, result, err = "", {}, f"{type(exc).__name__}: {exc}"[:300]

    elapsed = round(time.time() - t0, 1)
    rep = aistyle.analyze(result) if result else {"ok": False, "reason": err}
    out = {"group": name, "model": model or "default", "elapsed": elapsed,
           "error": err, "article": result, "style": rep, "raw_len": len(raw)}
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    score = rep.get("ai_score")
    print(f"  [{name}] 完成 {elapsed}s  ai_score={score}"
          f"{'  错误:' + err if err else ''}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--article", type=int, default=72)
    ap.add_argument("--only", default="A,B,C")
    ap.add_argument("--model", default="qwen-plus",
                    help="统一使用的模型。默认 qwen-plus —— "
                         ".env 里的 qwen3.7-flash 免费额度已耗尽(403),没法当基线")
    ap.add_argument("--alt-model", default="",
                    help="额外对比一个模型(用 A 组 prompt),留空则跳过 D 组")
    ap.add_argument("--reuse", action="store_true")
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    topic, material, _refs = load_case(args.article)
    print(f"素材来源:文章 #{args.article},material {len(material)} 字\n"
          f"选题:{topic.get('title', '')[:50]}\n"
          f"统一模型:{args.model}\n")

    sys_p, usr_p = assemble_prompt(TEMPLATE_ID, STRUCTURE_ID, topic, material)
    groups = [g.strip().upper() for g in args.only.split(",") if g.strip()]
    model = args.model

    results: dict[str, dict] = {}

    if "A" in groups:
        results["A"] = run_group("A_现状", sys_p, usr_p, model, args.reuse)

    if "B" in groups:
        sys_b = sys_p.replace(LAYOUT_RULES, NEW_LAYOUT).replace(LAYOUT_EXAMPLE, NEW_EXAMPLE)
        if sys_b == sys_p:
            print("  ⚠️ B 组替换没命中,排版规则文本可能变了,检查 LAYOUT_RULES")
        results["B"] = run_group("B_排版规则", sys_b, usr_p, model, args.reuse)

    if "B2" in groups:
        sys_b2 = sys_p.replace(LAYOUT_RULES, NEW_LAYOUT).replace(LAYOUT_EXAMPLE, NEW_EXAMPLE)
        sys_b2, n = OLD_BODY_DESC_RE.subn(NEW_BODY_DESC, sys_b2)
        if n == 0:
            print("  ⚠️ B2 组没匹配到 body 描述,模板文本可能变了,检查 OLD_BODY_DESC_RE")
        results["B2"] = run_group("B2_结构改造", sys_b2, usr_p, model, args.reuse)

    if "C" in groups:
        print("  [C] 先提炼事实…", flush=True)
        block, stat = _facts_block(material, model=model)
        print(f"  [C] 提取到 {stat.get('facts', 0)} 条事实")
        results["C"] = run_group("C_事实清单", _inject_facts(sys_p, block),
                                 usr_p, model, args.reuse)

    if "D" in groups and args.alt_model:
        results["D"] = run_group("D_换模型", sys_p, usr_p, args.alt_model, args.reuse)

    # ---- 汇总 ----
    print("\n" + "=" * 66)
    print(f"{'组':<12}{'ai_score':>9}{'句长CV':>8}{'段CV':>7}{'具体性':>8}{'字数':>7}")
    print("-" * 66)
    base = (results.get("A") or {}).get("style") or {}
    for key in ("A", "B", "B2", "C", "D"):
        r = results.get(key)
        if not r:
            continue
        s = r.get("style") or {}
        if not s.get("ok"):
            print(f"{r['group']:<12}{'失败':>9}")
            continue
        m = s.get("metrics") or {}
        def v(k):
            x = (m.get(k) or {}).get("value")
            return "-" if x is None else (f"{x:.2f}" if isinstance(x, float) else str(x))
        body = (r.get("article") or {}).get("body") or ""
        delta = ""
        if base.get("ok") and key != "A":
            d = s["ai_score"] - base["ai_score"]
            delta = f"  ({d:+.1f})"
        print(f"{r['group']:<12}{s['ai_score']:>9}{v('sentence_cv'):>8}"
              f"{v('para_cv'):>7}{v('concreteness'):>8}{len(body):>7}{delta}")

    print("\n说明:ai_score 越低越像人写;括号内是相对 A 组的变化。")
    print(f"原始文本与明细:{OUT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
