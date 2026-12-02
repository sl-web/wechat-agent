"""本轮 UI/算法改造的终验截图(仅本机 8100 临时实例,不碰生产端口)。

用法:
    python scripts/shot_v3.py [base_url]
产出:docs/screenshots/v3/*.png
"""
from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "screenshots" / "v3"

SHOTS = [
    ("01-dashboard", "#/dashboard", 1200),
    ("02-analyze", "#/analyze", 1200),
    ("03-articles", "#/articles", 1200),
    ("04-backfill", "#/backfill", 1200),
    ("05-review", "#/review", 1000),
    ("06-monitor", "#/monitor", 1000),
    ("07-panel", "#/panel", 1000),
]


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8100"
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 960}, device_scale_factor=1)
        for name, hash_, wait in SHOTS:
            page.goto(f"{base}/{hash_}", wait_until="networkidle")
            page.wait_for_timeout(wait)
            page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
            print("ok", name)
            # 顺手把侧边导航文案打印出来,便于确认单入口是否生效
        if page.locator(".side-nav").count():
            labels = page.locator(".side-nav .side-item").all_inner_texts()
            print("nav:", labels)
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
