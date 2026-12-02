"""聊天窗口的验证截图(打隔离副本上的 8100,不碰生产库)。

流程:空态 → 发一句真话(会真调工具)→ 看工具轨迹与回复 → 抽屉在别的页面唤起。
"""
from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "screenshots" / "chat"


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8100"
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1440, "height": 960})

        # 1) 空态
        pg.goto(f"{base}/#/chat", wait_until="networkidle")
        pg.wait_for_timeout(900)
        pg.screenshot(path=str(OUT / "01-empty.png"), full_page=False)

        # 2) 真发一句话:让它抓取+分析+读报告
        pg.fill("textarea.ta", "现在有哪些热点值得写?给我三五个,带上素材 id")
        pg.click("button:has-text('发送')")
        # 长任务:轮询到"处理中"消失(最多 180s)
        for _ in range(180):
            pg.wait_for_timeout(1000)
            if pg.locator(".thinking").count() == 0:
                break
        pg.wait_for_timeout(1200)
        pg.screenshot(path=str(OUT / "02-reply.png"), full_page=False)

        # 3) 展开一条工具轨迹,看参数与原始输出
        items = pg.locator(".trail-item")
        print("tool cards:", items.count())
        if items.count():
            items.first.click()
            pg.wait_for_timeout(400)
            pg.screenshot(path=str(OUT / "03-tool-detail.png"), full_page=False)

        # 4) 抽屉:切到看板再按 Alt+C 唤起
        pg.goto(f"{base}/#/dashboard", wait_until="networkidle")
        pg.wait_for_timeout(800)
        pg.keyboard.press("Alt+c")
        pg.wait_for_timeout(700)
        pg.screenshot(path=str(OUT / "04-drawer.png"), full_page=False)

        # 5) 抽屉里接着问:验证共享会话
        pg.fill(".drawer textarea.ta", "现在用的是什么写作风格?一句话说清")
        pg.click(".drawer button:has-text('发送')")
        for _ in range(120):
            pg.wait_for_timeout(1000)
            if pg.locator(".drawer .thinking").count() == 0:
                break
        pg.wait_for_timeout(1000)
        pg.screenshot(path=str(OUT / "05-drawer-reply.png"), full_page=False)
        b.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
