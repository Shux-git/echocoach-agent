def test_health(client):
    res = client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert "model" in body


def test_graph(client):
    res = client.get("/graph")
    assert res.status_code == 200
    assert isinstance(res.json(), dict)


def test_vocabulary_requires_user_id_and_returns_items(client):
    assert client.get("/vocabulary?user_id=").status_code == 400
    res = client.get("/vocabulary?user_id=pytest-user")
    assert res.status_code == 200
    items = res.json()["items"]
    assert len(items) >= 60
    assert all(item["group"] in {"未学", "学习中", "已掌握"} for item in items)


def test_chat_rejects_blank_user(client):
    res = client.post("/chat", json={"session_id": "s", "user_id": " ", "message": "hi"})
    assert res.status_code == 400


def test_chat_passes_voice_confidence_flag(main_module, client, monkeypatch):
    captured = {}

    def fake_agent(user_input, user_id, history, allow_pronounce_score=True):
        captured["user_input"] = user_input
        captured["user_id"] = user_id
        captured["allow"] = allow_pronounce_score
        captured["last"] = history[-1]["content"]
        return "Hello! Shall we practice?", []

    monkeypatch.setattr(main_module, "run_agent", fake_agent)

    res = client.post(
        "/chat",
        json={"session_id": "pytest-s-voice", "user_id": "pytest-user", "message": "Hi", "confidence": 0.9},
    )
    assert res.status_code == 200
    assert res.json()["reply"] == "Hello! Shall we practice?"
    assert captured["allow"] is True
    assert captured["last"] == "Hi"

    res = client.post(
        "/chat",
        json={"session_id": "pytest-s-text", "user_id": "pytest-user", "message": "Hi"},
    )
    assert res.status_code == 200
    assert captured["allow"] is False


def test_chat_stream_emits_sse(main_module, client, monkeypatch):
    def fake_stream(user_input, user_id, history, allow_pronounce_score=True):
        yield {"type": "text", "text": "Hello"}
        yield {"type": "done", "reply": "Hello"}

    monkeypatch.setattr(main_module, "run_agent_stream", fake_stream)
    with client.stream(
        "POST",
        "/chat/stream",
        json={"session_id": "pytest-s-stream", "user_id": "pytest-user", "message": "Hi"},
    ) as res:
        assert res.status_code == 200
        body = "".join(res.iter_text())
    assert '"type": "memory"' in body
    assert '"type": "text"' in body
    assert '"type": "done"' in body


def test_api_key_protection_and_request_id(main_module, client, monkeypatch):
    monkeypatch.setattr(main_module, "APP_API_KEY", "test-secret")

    # /health 始终公开
    res = client.get("/health", headers={"X-Request-ID": "req-123"})
    assert res.status_code == 200
    assert res.headers.get("x-request-id") == "req-123"

    # 受保护接口：无 key / 错 key 返回 401，正确 key 放行
    assert client.get("/vocabulary?user_id=pytest-user").status_code == 401
    assert (
        client.get("/vocabulary?user_id=pytest-user", headers={"X-API-Key": "wrong"}).status_code
        == 401
    )
    res = client.get("/vocabulary?user_id=pytest-user", headers={"X-API-Key": "test-secret"})
    assert res.status_code == 200
    assert res.headers.get("x-request-id")