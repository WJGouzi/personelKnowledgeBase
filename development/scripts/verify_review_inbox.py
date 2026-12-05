"""Exercise the real Vue inbox with isolated browser API fixtures."""

import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

BASE_URL = "http://127.0.0.1:5173"
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def fixture_route():
    sources = [{
        "id": key, "title": title, "kind": "file", "status": "ready", "active": True,
        "current_version_id": f"version-{key}", "created_at": "2026-01-01", "versions": [],
    } for key, title in [("check", "巡检清单"), ("handbook", "维护手册")]]
    left, right = [{
        "chunk_id": f"chunk-{source['id']}", "source_id": source["id"],
        "version_id": source["current_version_id"], "title": source["title"], "version": 1,
        "location": "第 2 段", "text": "每月检查紧固件和护罩。",
    } for source in sources]
    relation = {
        "card_id": "section", "to": "handbook", "from": "section", "card_title": "月度检查",
        "source_title": "维护手册", "card_version_id": "version-check",
        "source_version_id": "version-handbook", "review_status": "pending", "decision": "",
        "method": "lexical", "score": 0.7, "source_evidence": [left], "target_evidence": [right],
    }
    unsupported = {**relation, "card_id": "unsupported", "card_title": "缺失目标章节", "target_evidence": []}
    compare = {
        "id": "compare", "source_ids": ["check", "handbook"], "kind": "comparison", "status": "pending",
        "content": "两份资料都要求月检。", "evidence": [left, right], "decision": "", "can_confirm": True,
    }
    failed = {
        **compare, "id": "failed", "can_confirm": False, "evidence": [],
        "job": {"id": "retryable", "status": "failed", "error": "模型超时", "stage": "比较失败"},
    }
    wiki = {
        "id": "wiki", "title": "月检流程", "revision": 1, "status": "compiled", "history": [],
        "content": "固定标题\n说明\n旧正文\n归档\n固定页脚", "evidence": [left],
    }
    suggestion = {"kind": "suggestion", "content": "建议更新检查周期。", "evidence": [left]}
    manual = {**wiki, "id": "manual", "title": "人工检查手册", "history": [suggestion]}
    file = {
        "wiki_id": "wiki", "title": wiki["title"], "revision": 1, "disk_sha256": "new-hash",
        "path": "wiki/topics/wiki.md", "status": "pending", "content": wiki["content"].replace("旧正文", "修改后正文"),
    }
    same_file = {**file, "title": "已同步正文", "disk_sha256": "old-hash", "content": wiki["content"]}
    feedback = {"id": "feedback", "answer_id": "answer", "kind": "incorrect", "status": "pending",
                "comment": "遗漏高负荷条件。", "question": "如何进行日常检查？"}
    state = {"relation_attempts": 0, "retry_calls": 0, "file": file}

    def route(request_route):
        request = request_route.request
        path = request.url.split("/api/", 1)[1].split("?", 1)[0]
        if request.method == "GET":
            values = {
                "sources": sources, "overview": {"routes": [], "jobs": [], "nas": {"mounted": True}},
                "nas/scan": {"entries": []},
                "nas/status": {"mounted": True, "directories": []}, "reviews": [compare, failed],
                "knowledge/relations": {"items": [relation, unsupported], "total": 1,
                                        "pending": int(relation["review_status"] == "pending")},
                "wiki": [wiki, manual], "wiki/file-imports": [state["file"], same_file] if state["file"] else [],
                "feedback": [feedback], "answers/answer": {"id": "answer", "content": "原回答要求每月检查。", "evidence": [left]},
            }
            if path == "setup":
                request_route.fulfill(status=503, json={"detail": "fixture"})
            else:
                request_route.fulfill(json=values.get(path, []))
            return
        body = request.post_data_json or {}
        if path == "knowledge/relations":
            state["relation_attempts"] += 1
            if state["relation_attempts"] == 1:
                request_route.fulfill(status=409, json={"detail": "原文暂时无法确认"})
                return
            assert body["decision"] == "两侧原文均提到月检"
            relation.update(review_status=body["status"], decision=body["decision"])
            response = {"reviewed_at": "2026-01-01T00:00:00Z"}
        elif path == "reviews/compare":
            compare.update(status=body["status"], decision=body["decision"])
            response = compare
        elif path == "jobs/retryable/retry":
            state["retry_calls"] += 1
            failed["job"].update(status="queued", error="", stage="等待比较")
            response = failed["job"]
        elif path == "wiki/file-imports/scan":
            response = [state["file"], same_file]
        elif path == "wiki/file-imports/wiki/decide":
            assert body == {"sha256": "new-hash", "revision": 1, "status": "accepted"}
            wiki["history"].append({"kind": "revision", "content": wiki["content"], "evidence": wiki["evidence"],
                                    "nas_import": {"path": file["path"], "content": file["content"]}})
            wiki.update(content=file["content"], status="draft", revision=2)
            state["file"] = None
            response = {"revision": 2, "status": "imported"}
        elif path == "wiki/manual/suggestions/0/apply":
            assert body["revision"] == 1
            suggestion["review_status"] = "accepted"
            manual.update(content=suggestion["content"], status="draft", revision=2)
            response = manual
        elif path == "feedback/feedback/resolve":
            feedback["status"] = "resolved"
            response = feedback
        else:
            raise AssertionError(f"Unexpected fixture write {request.method} /{path}")
        request_route.fulfill(json=response)

    return route, state, failed, [left, right]


def open_inbox(browser, width):
    page = browser.new_page(viewport={"width": width, "height": 860}, has_touch=width < 500)
    route, state, failed, evidence = fixture_route()
    page.route("**/api/**", route)
    page.goto(BASE_URL, wait_until="domcontentloaded")
    page.get_by_role("button", name="待核查事项", exact=True).click()
    inbox = page.get_by_label("审核收件箱")
    expect(inbox.get_by_role("button", name=re.compile(r"^待处理\s*5$"))).to_be_visible()
    return page, inbox, state, failed, evidence


def desktop(browser):
    page, inbox, state, failed, evidence = open_inbox(browser, 1366)

    def tab(label, count):
        return inbox.get_by_role("button", name=re.compile(rf"^{label}\s*{count}$"))

    expect(inbox.get_by_text("缺失目标章节", exact=False)).to_have_count(0)
    expect(inbox.get_by_text("已同步正文", exact=True)).to_have_count(0)
    expect(inbox.get_by_role("heading", name="目标资料原文")).to_be_visible()
    inbox.get_by_role("button", name="确认关系", exact=True).click()
    expect(inbox.get_by_role("alert")).to_have_text("请填写审核依据")
    assert state["relation_attempts"] == 0
    reason = inbox.get_by_label("审核依据")
    reason.fill("两侧原文均提到月检")
    inbox.get_by_role("button", name="确认关系", exact=True).click()
    expect(page.get_by_text("原文暂时无法确认", exact=True)).to_be_visible()
    expect(reason).to_have_value("两侧原文均提到月检")
    inbox.get_by_role("button", name="确认关系", exact=True).click()
    expect(tab("待处理", 4)).to_be_visible()
    expect(inbox.get_by_role("heading", name="巡检清单 / 维护手册", exact=True)).to_be_visible()
    inbox.get_by_label("审核依据").fill("两份资料的适用条件一致")
    inbox.get_by_role("button", name="记录结论", exact=True).click()
    expect(tab("待处理", 3)).to_be_visible()
    expect(inbox.get_by_role("heading", name="NAS 修改正文", exact=True)).to_be_visible()
    expect(inbox.get_by_text("修改后正文", exact=False).first).to_be_visible()
    inbox.get_by_role("button", name="导入为草稿", exact=True).click()
    expect(tab("待处理", 2)).to_be_visible()
    inbox.get_by_role("button", name="应用为草稿", exact=True).click()
    expect(tab("待处理", 1)).to_be_visible()
    expect(inbox.get_by_text("原回答要求每月检查。", exact=True)).to_be_visible()
    inbox.get_by_role("button", name="标记已处理", exact=True).click()
    expect(tab("待处理", 0)).to_be_visible()
    inbox.get_by_role("button", name="已处理", exact=True).click()
    expect(inbox.get_by_text("两侧原文均提到月检", exact=False)).to_be_visible()
    expect(inbox.get_by_role("button", name=re.compile("已导入.*月检流程"))).to_be_visible()
    tab("处理进度", 1).click()
    expect(inbox.get_by_text("模型超时", exact=True)).to_be_visible()
    expect(inbox.get_by_role("button", name="记录结论", exact=True)).to_have_count(0)
    inbox.get_by_role("button", name="重试比较", exact=True).click()
    expect(inbox.get_by_role("button", name="重试比较", exact=True)).to_have_count(0)
    assert state["retry_calls"] == 1
    failed.update(can_confirm=True, evidence=evidence)
    failed["job"].update(status="done", stage="完成")
    expect(tab("待处理", 1)).to_be_visible(timeout=12000)
    page.close()


def mobile(browser):
    page, inbox, _, _, _ = open_inbox(browser, 320)
    expect(inbox.get_by_role("heading", name="目标资料原文")).to_be_hidden()
    inbox.get_by_role("button", name=re.compile("章节关系.*月度检查")).click()
    expect(inbox.get_by_role("heading", name="目标资料原文")).to_be_visible()
    expect(inbox.get_by_label("事项列表")).to_be_hidden()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    inbox.get_by_role("button", name="返回列表", exact=True).click()
    expect(inbox.get_by_label("事项列表")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.close()


def main():
    with sync_playwright() as playwright:
        options = {"executable_path": str(CHROME)} if CHROME.is_file() else {}
        with playwright.chromium.launch(**options) as browser:
            desktop(browser)
            mobile(browser)
    print("Review inbox verified on desktop and at 320 px")


if __name__ == "__main__":
    main()
