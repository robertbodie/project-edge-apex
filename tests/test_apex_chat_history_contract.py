"""Regression: long AI replies must not poison subsequent chat requests."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
from apex_ai import router


def test_chat_history_rejects_oversized_reply():
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    response = client.post("/api/apex/chat", json={
        "message": "Analyze BTC", "history": [
            {"role": "assistant", "content": "x" * 1500}
        ]
    })
    assert response.status_code == 422


def test_chat_history_accepts_bounded_reply():
    from apex_ai import ChatRequest
    request = ChatRequest(message="Analyze BTC", history=[
        {"role": "assistant", "content": "x" * 1200}
    ])
    assert len(request.history[0].content) == 1200
