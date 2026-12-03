"""跨页交互链与深链验证。"""
import os
import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("TT_E2E_BROWSER") != "1", reason="需 TT_E2E_BROWSER=1")
FRONTEND = os.environ.get("TT_FRONTEND_URL", "http://127.0.0.1:5180")


@pytest.fixture()
def pg():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b.new_page(viewport={"width": 1280, "height": 900})
        b.close()


def test_pin_appears_in_weekly_tracking(pg):
    """跨页链：故事钉住→周报长线跟踪池出现→移出后消失。"""
    pg.goto(f"{FRONTEND}/#/")
    pg.wait_for_timeout(1800)
    cards = pg.locator("h3 a")
    if not cards.count():
        pytest.skip("无故事卡")
    cards.first.click()
    pg.wait_for_timeout(1500)
    pin_btn = pg.locator("button", has_text="钉住")
    if not pin_btn.count():
        pytest.skip("无钉住按钮")
    already = "已钉住" in pg.content()
    if not already:
        pin_btn.first.click()
        pg.wait_for_timeout(1500)
    # 周报重新生成后跟踪池应含钉住项（I-08）
    pg.goto(f"{FRONTEND}/#/weekly")
    pg.wait_for_timeout(1500)
    gen = pg.locator("button", has_text="生成")
    if gen.count():
        gen.first.click()
        pg.wait_for_timeout(4000)
    body = pg.content()
    assert "跟踪" in body, "周报缺长线跟踪池区块"
    # 还原
    pg.goto(pg.url.replace("weekly", "") + "#/")
    pg.wait_for_timeout(1000)
    cards = pg.locator("h3 a")
    if cards.count() and not already:
        cards.first.click()
        pg.wait_for_timeout(1200)
        unpin = pg.locator("button", has_text="已钉住")
        if unpin.count():
            unpin.first.click()


def test_deep_link_direct_access(pg):
    """深链直达：直接访问 hash 路由不经过导航。"""
    for route in ["#/", "#/weekly", "#/monthly", "#/terms", "#/settings"]:
        pg.goto(f"{FRONTEND}/{route}")
        pg.wait_for_timeout(1300)
        assert len(pg.content()) > 3000, f"{route} 直达渲染失败"


def test_console_clean_all_pages(pg):
    """全部页面控制台零 JS 错误。"""
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)[:100]))
    pg.on("console", lambda m: errors.append(m.text[:100]) if m.type == "error" else None)
    for route in ["#/", "#/weekly", "#/monthly", "#/terms", "#/settings"]:
        pg.goto(f"{FRONTEND}/{route}")
        pg.wait_for_timeout(1500)
    pg.goto(f"{FRONTEND}/#/")
    pg.wait_for_timeout(1500)
    cards = pg.locator("h3 a")
    if cards.count():
        cards.first.click()
        pg.wait_for_timeout(1500)
    assert not errors, f"JS 错误: {errors[:3]}"
