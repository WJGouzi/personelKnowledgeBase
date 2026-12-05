"""Local browser verification; screenshots stay outside the project."""

from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def main():
    failures = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            headless=True,
        )
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        page.on("pageerror", lambda error: failures.append(str(error)))
        page.goto("http://127.0.0.1:5173", wait_until="networkidle")
        expect(page.get_by_role("heading", name="工作台", exact=True)).to_be_visible()
        expect(page.get_by_text("NAS 已连接", exact=True)).to_be_visible()
        for label in [
            "资料库",
            "NAS 存储",
            "检索与问答",
            "知识 Wiki",
            "比较与审核",
            "模型与平台",
            "任务中心",
        ]:
            page.get_by_role("button", name=label, exact=True).click()
            expect(page.get_by_role("heading", name=label, exact=True)).to_be_visible()
        page.get_by_role("button", name="工作台", exact=True).click()
        page.get_by_role("button", name="NAS 状态", exact=True).click()
        expect(page.get_by_role("heading", name="NAS 存储", exact=True)).to_be_visible()
        expect(page.get_by_role("dialog")).to_have_count(0)
        expect(page.get_by_text("固定路径，不需要选择文件夹", exact=True)).to_be_visible()
        page.get_by_role("button", name="检查读写", exact=True).click()
        expect(page.get_by_role("status")).to_contain_text("NAS 读写与读回校验通过", timeout=20000)
        expect(page.get_by_role("button", name="手动导入已有文件", exact=True)).to_be_enabled(
            timeout=15000
        )
        page.get_by_role("button", name="手动导入已有文件", exact=True).click()
        expect(page.get_by_role("heading", name="手动导入已有文件", exact=True)).to_be_visible(
            timeout=15000
        )
        page.get_by_role("button", name="关闭窗口", exact=True).click()
        page.get_by_role("button", name="模型与平台", exact=True).click()
        page.get_by_role("button", name="添加平台", exact=True).first.click()
        expect(page.get_by_role("dialog")).to_be_visible()
        expect(page.get_by_label("API Key", exact=True)).to_have_attribute("type", "password")
        page.get_by_role("button", name="关闭窗口", exact=True).click()
        page.get_by_role("button", name="资料库", exact=True).click()
        page.get_by_role("button", name="添加链接", exact=True).click()
        expect(page.get_by_label("链接地址")).to_be_visible()
        page.get_by_role("button", name="关闭窗口", exact=True).click()
        page.get_by_role("button", name="工作台", exact=True).click()
        screenshot = Path("/tmp/knowledgebase-ui-desktop.png")
        page.screenshot(path=str(screenshot), full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            "Desktop horizontal overflow"
        )
        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.get_by_role("heading", name="工作台", exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            "Mobile horizontal overflow"
        )
        page.screenshot(path="/tmp/knowledgebase-ui-mobile.png", full_page=True)
        page.get_by_role("button", name="NAS 状态", exact=True).click()
        expect(page.get_by_role("heading", name="NAS 存储", exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            "NAS page mobile horizontal overflow"
        )
        page.screenshot(path="/tmp/knowledgebase-nas-mobile.png", full_page=True)
        page.get_by_role("button", name="工作台", exact=True).click()
        # Browser-only fixture verifies populated layout without touching NAS or the database.
        page.route(
            "**/api/sources",
            lambda route: route.fulfill(
                json=[
                    {
                        "id": "layout-test",
                        "title": "__NAS验收-12345678901234567890123456789012-手册.txt",
                        "kind": "file",
                        "active": True,
                        "status": "ready",
                        "created_at": "2026-11-09T00:00:00Z",
                        "versions": [],
                    }
                ]
            ),
        )
        page.reload(wait_until="networkidle")
        expect(page.locator(".source-list-item")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            "Long filename causes mobile horizontal overflow"
        )
        assert not failures, failures
        browser.close()
    print(
        "PASS: eight pages, NAS status without file chooser, read-write probe, "
        "model/link/manual-import dialogs, masked key input, desktop/mobile, "
        "long filename layout, no page errors"
    )
    print("Screenshots saved outside project under /tmp/knowledgebase-ui-*.png")


if __name__ == "__main__":
    main()
