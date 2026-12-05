def make_page(client, title, content=""):
    response = client.post("/api/wiki", json={
        "title": title, "content": content, "generate": False,
        "category_id": "test-category",
    })
    assert response.status_code == 201, response.text
    return response.json()["wiki_id"]


def test_explicit_wiki_links_and_backlinks_grow_without_source_files(client):
    target = make_page(client, "维护规范")
    source = make_page(client, "检查记录", "参见 [[维护规范]]。")
    graph = client.get("/api/knowledge/graph").json()
    assert {target, source}.issubset({node["id"] for node in graph["nodes"]})
    edge = next(row for row in graph["edges"] if row["from"] == source and row["to"] == target)
    assert (edge["kind"], edge["title"], edge["relation_type"]) == ("wiki_link", "笔记明确链接", "reference")
    links = client.get(f"/api/wiki/{target}/links").json()
    assert links["backlinks"] == [{"id": source, "title": "检查记录"}]
    assert client.get(f"/api/wiki/{source}/links").json()["outgoing"] == [
        {"id": target, "title": "维护规范"}
    ]

    updated = client.patch(f"/api/wiki/{target}", json={
        "title": "新版维护规范", "content": "", "revision": 1,
    })
    assert updated.status_code == 200, updated.text
    assert client.get(f"/api/wiki/{target}/links").json()["backlinks"]

    archived = client.delete(f"/api/wiki/{target}?revision=2")
    assert archived.status_code == 200, archived.text
    graph = client.get("/api/knowledge/graph").json()
    assert all(edge.get("kind") != "wiki_link" for edge in graph["edges"])
    assert client.get(f"/api/wiki/{source}/links").json()["outgoing"] == []
