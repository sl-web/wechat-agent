"""交互态截图:自定义日期范围 + 全量范围的聚类报告。

仅打本机临时实例(默认 127.0.0.1:8100)。
"""
from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "screenshots" / "v3"


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8100"
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 960})
        page.goto(f"{base}/#/analyze", wait_until="networkidle")
        page.wait_for_timeout(800)

        # 1) 自定义:点开后面板应出现两个日期框
        page.get_by_text("自定义", exact=True).click()
        page.wait_for_timeout(400)
        inputs = page.locator('input[type="date"]')
        print("date inputs:", inputs.count())
        if inputs.count() >= 2:
            # 跨月区间,验证「按区间过滤 + 实时重聚类」
            inputs.nth(0).fill("2026-09-01")
            inputs.nth(1).fill("2026-11-30")
            page.wait_for_timeout(200)
            page.screenshot(path=str(OUT / "02b-analyze-custom-range.png"), full_page=True)
            # 回车/按钮触发查询
            btn = page.get_by_text("查询", exact=True)
            if btn.count():
                btn.first.click()
            page.wait_for_timeout(2500)
        page.screenshot(path=str(OUT / "02c-analyze-range-result.png"), full_page=True)
        print("left panel text:", page.locator(".card").first.inner_text()[:200].replace("\n", " | "))

        # 2) 全部时间:看聚类报告主体
        page.get_by_text("全部时间", exact=True).click()
        page.wait_for_timeout(3000)
        page.screenshot(path=str(OUT / "02d-analyze-all.png"), full_page=True)
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
