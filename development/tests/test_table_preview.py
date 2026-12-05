from io import BytesIO

from openpyxl import Workbook


def upload_file(client, name, payload):
    response = client.post("/api/sources/upload", files={"file": (name, payload)}, data={"category_id": "test-category"})
    assert response.status_code == 201, response.text
    assert client.kb_app.state.workflow.run_one()
    return response.json()


def test_xlsx_preview_and_exact_column_statistics(client):
    workbook = Workbook()
    first = workbook.active
    first.title = "巡检一"
    first.append(["日期", "读数", "工单"])
    first.append(["12-02", 5, 1])
    first.append(["12-03", "=2+10", 2])
    first.append(["12-04", 7, 3])
    first.append(["12-05", None, 4])
    second = workbook.create_sheet("巡检二")
    second.append(["编号", "数量"])
    second.append([1, 60])
    buffer = BytesIO()
    workbook.save(buffer)
    upload = upload_file(client, "巡检表.xlsx", buffer.getvalue())
    base = f"/api/versions/{upload['version_id']}/table"
    data = client.get(base).json()
    assert data["sheets"] == ["巡检一", "巡检二"] and data["headers"] == ["日期", "读数", "工单"]
    assert data["rows"][1][1] == "=2+10"
    stats = client.get(base, params={"column": 2}).json()
    assert stats == {"scanned": 4, "truncated": False, "numeric": 2, "blank": 1,
                     "non_numeric": 1, "sum": "12", "mean": "6", "min": "5", "max": "7"}
    assert client.get(base, params={"sheet": "巡检二", "column": 2}).json()["sum"] == "60"
    assert client.get(base, params={"sheet": "未知"}).status_code == 404


def test_csv_statistics_are_based_on_the_column_and_preview_is_paginated(client):
    rows = ["位置,浓度", *[f"位置{i},{i}.5" for i in range(35)], "缺失,", "待检,待确认"]
    upload = upload_file(client, "样本.csv", "\n".join(rows).encode())
    base = f"/api/versions/{upload['version_id']}/table"
    assert client.get(base).json()["has_more"]
    last = client.get(base, params={"page": 2}).json()
    assert len(last["rows"]) == 7 and not last["has_more"]
    stats = client.get(base, params={"column": 2}).json()
    assert stats["numeric"] == 35 and stats["non_numeric"] == stats["blank"] == 1 and stats["mean"] == "17.5"


def test_image_ocr_keeps_original_and_indexes_real_recognition_text(client, monkeypatch):
    monkeypatch.setattr("kb.parsing.recognize_image", lambda _: "图中设备的巡检编号为 711。")
    upload = upload_file(client, "巡检照片.png", b"synthetic bytes handled by mocked OCR")
    source = client.get(f"/api/sources/{upload['source_id']}/content").json()
    assert source["version"]["parse_report"]["image_ocr"]
    assert source["chunks"][0]["location"] == "图片 OCR"
    assert "711" in source["chunks"][0]["text"]
    hits = client.post("/api/search", json={"mode": "keyword", "query": "巡检编号 711"}).json()["evidence"]
    assert hits[0]["source_id"] == upload["source_id"]
    blob = client.get(f"/api/versions/{upload['version_id']}/file")
    assert blob.content == b"synthetic bytes handled by mocked OCR" and blob.headers["content-type"] == "image/png"
