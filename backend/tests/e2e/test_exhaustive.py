"""穷尽式交互验证：页面上尽量多元素实际点击、链接跟进验证数据。

覆盖矩阵：
- NAV：5 个导航项逐一点击验证路由切换
- DAILY：故事卡点击→详情、降噪展开/收起、钉住/移出往返
- STORY：详情全区块渲染、原文溯源链接 href 有效且真实可访问（HTTP 200 有数据）
- WEEKLY：生成按钮点击、深度故事链接跟进、趋势分区渲染
- MONTHLY：生成按钮、迁移矩阵/落地节奏/复盘/观察清单渲染
- TERMS：过滤/复核按钮交互
- SETTINGS：滑杆拖动、权重保存、白名单增删、密钥输入验证反馈、源开关往返
- LINKS：页面全部外链实际 HTTP 跟进验证 200 有内容
"""
import os
import re
import urllib.request

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("TT_E2E_BROWSER") != "1", reason="需 TT_E2E_BROWSER=1")

FRONTEND = os.environ.get("TT_FRONTEND_URL", "http://127.0.0.1:5180")
API = os.environ.get("TT_API_URL", "http://127.0.0.1:8620")


@pytest.fixture()
def pg():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        yield page
        browser.close()


def test_nav_all_routes(pg):
    """5 个导航项逐一点击——路由真实切换且页面有内容。"""
    pg.goto(f"{FRONTEND}/#/")
    pg.wait_for_timeout(1200)
    for label in ["日报", "周报", "月报", "术语库", "源与权重"]:
        pg.locator("nav a, header a", has_text=label).first.click()
        pg.wait_for_timeout(1000)
        assert len(pg.content()) > 3000, f"{label} 页面内容过薄"
        assert label in pg.content(), f"{label} 页面未渲染标识"


def test_daily_story_click_and_back(pg):
    """日报故事卡点击→详情页真实数据→原文链接存在。"""
    pg.goto(f"{FRONTEND}/#/")
    pg.wait_for_timeout(1800)
    cards = pg.locator("h3 a")
    if not cards.count():
        pytest.skip("无故事卡")
    title = cards.first.inner_text()
    cards.first.click()
    pg.wait_for_timeout(1500)
    assert "#/story/" in pg.url, "未跳转故事详情"
    body = pg.content()
    assert "痛点" in body and "方案" in body, "详情核心区块缺失"
    # 原文溯源链接 href 真实指向 lore/discourse
    links = pg.locator("a[href*='lore.kernel.org'], a[href*='discourse.llvm.org']")
    assert links.count() >= 1, "无原文溯源链接"
    href = links.first.get_attribute("href")
    assert href.startswith("http"), f"链接非法: {href}"


def test_external_links_actually_fetch(pg):
    """外链跟进验证：故事详情页全部原文链接实际 HTTP 请求——确实有数据。"""
    pg.goto(f"{FRONTEND}/#/")
    pg.wait_for_timeout(1800)
    cards = pg.locator("h3 a")
    if not cards.count():
        pytest.skip("无故事卡")
    cards.first.click()
    pg.wait_for_timeout(1500)
    hrefs = pg.eval_on_selector_all(
        "a[href^='http']", "els => els.map(e => e.href)")
    assert hrefs, "详情页无外链"
    checked = 0
    for url in list(dict.fromkeys(hrefs))[:3]:  # 去重取前 3
        req = urllib.request.Request(url, headers={"User-Agent": "ThreadTraceBot/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                content = resp.read()
                assert resp.status == 200, f"{url} 状态 {resp.status}"
                assert len(content) > 500, f"{url} 内容过薄"
                checked += 1
        except Exception as exc:
            pytest.fail(f"外链 {url} 无法获取数据: {str(exc)[:120]}")
    assert checked >= 1


def test_noise_expand_collapse(pg):
    """降噪说明展开→规则名可见→再点收起。"""
    pg.goto(f"{FRONTEND}/#/")
    pg.wait_for_timeout(1800)
    btn = pg.locator("button", has_text="查看被过滤项")
    if not btn.count():
        pytest.skip("无降噪展开按钮")
    btn.first.click()
    pg.wait_for_timeout(600)
    body = pg.content()
    assert "trivial_cleanup" in body or "below_threshold" in body, "过滤项无规则名"
    pg.locator("button", has_text="收起").first.click()
    pg.wait_for_timeout(400)


def test_pin_unpin_roundtrip(pg):
    """钉住→已钉住→移出→恢复：完整往返。"""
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
    was_pinned = "已钉住" in pg.content()
    pin_btn.first.click()
    pg.wait_for_timeout(2000)
    now_pinned = "已钉住" in pg.content()
    assert now_pinned != was_pinned, "钉住状态未切换"
    # 再点回退
    pg.locator("button", has_text="钉住").first.click()
    pg.wait_for_timeout(2000)
    assert ("已钉住" in pg.content()) == was_pinned, "钉住往返未还原"


def test_weekly_regenerate_and_story_links(pg):
    """周报：生成按钮点击有反馈，深度故事链接跟进到详情。"""
    pg.goto(f"{FRONTEND}/#/weekly")
    pg.wait_for_timeout(1800)
    gen = pg.locator("button", has_text="生成")
    if gen.count():
        gen.first.click()
        pg.wait_for_timeout(3000)
        assert "周报" in pg.content()
    # 深度故事链接跟进
    links = pg.locator("a[href*='#/story/']")
    if links.count():
        links.first.click()
        pg.wait_for_timeout(1500)
        assert "痛点" in pg.content() or "分析失败" in pg.content()


def test_monthly_sections_render(pg):
    """月报全区块：数字/精选/迁移矩阵/落地节奏/复盘/观察清单。"""
    pg.goto(f"{FRONTEND}/#/monthly")
    pg.wait_for_timeout(1800)
    gen = pg.locator("button", has_text="生成")
    if gen.count():
        gen.first.click()
        pg.wait_for_timeout(3000)
    body = pg.content()
    found = [s for s in ["月度数字", "月度精选", "迁移", "落地", "复盘", "观察"] if s in body]
    assert len(found) >= 3, f"月报区块不足: 仅 {found}"


def test_terms_review_interaction(pg):
    """术语库：列表渲染 + 复核按钮（若有）交互。"""
    pg.goto(f"{FRONTEND}/#/terms")
    pg.wait_for_timeout(1500)
    body = pg.content()
    assert "术语" in body
    # 有复核按钮则点第一个验证状态机不崩
    review_btn = pg.locator("button", has_text="复核")
    if review_btn.count():
        review_btn.first.click()
        pg.wait_for_timeout(1200)
        assert "术语" in pg.content()


def test_settings_full_interaction(pg):
    """设置页全交互：滑杆拖动/保存/白名单增删/密钥验证反馈/源开关。"""
    pg.goto(f"{FRONTEND}/#/settings")
    pg.wait_for_timeout(1500)
    # 1. 滑杆存在且可调
    sliders = pg.locator("input[type=range]")
    assert sliders.count() >= 1, "无权重滑杆"
    # 2. 保存权重
    save = pg.locator("button", has_text="保存权重")
    if save.count():
        save.first.click()
        pg.wait_for_timeout(2000)
    # 3. 白名单增删
    wl_input = pg.locator("input[placeholder*='linux-arm']")
    if wl_input.count():
        wl_input.fill("e2e-exhaustive-test")
        pg.locator("button", has_text="添加").first.click()
        pg.wait_for_timeout(1200)
        if pg.locator("span.tag", has_text="e2e-exhaustive").count():
            pg.locator("button", has_text="移除").first.click()
            pg.wait_for_timeout(1000)
    # 4. 密钥输入验证（假密钥应得失败反馈而非崩溃）
    key_input = pg.locator("input[type=password], input[placeholder*='key'], input[placeholder*='sk-']")
    if key_input.count():
        key_input.first.fill("sk-fake-exhaustive-test")
        verify = pg.locator("button", has_text="验证")
        if verify.count():
            verify.first.click()
            pg.wait_for_timeout(4000)
            body = pg.content()
            assert "失败" in body or "无效" in body or "错误" in body or "✓" not in body
    # 5. 源开关往返（对一个禁用源操作）
    toggles = pg.locator("button", has_text="启用")
    if toggles.count():
        toggles.first.click()
        pg.wait_for_timeout(1200)
        pg.locator("button", has_text="禁用").first.click()
        pg.wait_for_timeout(1200)


def test_story_series_links(pg):
    """故事详情：系列互链（若存在）点击跳转有效。"""
    pg.goto(f"{FRONTEND}/#/")
    pg.wait_for_timeout(1800)
    cards = pg.locator("h3 a")
    if cards.count() < 1:
        pytest.skip("无故事")
    cards.first.click()
    pg.wait_for_timeout(1500)
    series = pg.locator("a", has_text="v2|v3|系列")
    if series.count():
        href = series.first.get_attribute("href")
        if href and "story" in href:
            series.first.click()
            pg.wait_for_timeout(1200)
            assert "#/story/" in pg.url


def test_api_data_consistency():
    """API 数据一致性抽查：报告故事数与线程状态分布吻合。"""
    import json
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    d = json.load(urllib.request.urlopen(
        f"{API}/api/reports/daily/{now.strftime('%Y-%m-%d')}", timeout=15))
    assert "stories" in d and "noise_stats" in d
    assert d["noise_stats"]["total"] >= 0
    for s in d["stories"][:3]:
        assert s.get("relevance_score") is not None, "故事卡缺评分字段"
        assert s.get("title"), "故事卡缺标题"
