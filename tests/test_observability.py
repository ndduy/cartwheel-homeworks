"""HW2 Part D: authentication tests (offline; no Langfuse, Docker, or model key)."""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent.auth import AuthContext
from observability.instrument import record_tool_result
from server import app as server_app


@pytest.fixture
def server(world, tmp_path, monkeypatch):
    # Keep the repository's .sessions.db untouched.
    monkeypatch.setattr(server_app, "SESSIONS_DB", tmp_path / "sessions.db")
    server_app._SESSIONS.clear()
    yield server_app
    server_app._SESSIONS.clear()


def test_create_session_rejects_role_that_differs_from_database(server) -> None:
    # User 1 is a shopper in the database; claiming support must fail.
    with pytest.raises(HTTPException) as exc:
        server.create_session(server.SessionCreate(user_id=1, role="support"))
    assert exc.value.status_code == 403
    assert server._SESSIONS == {}


def test_token_for_one_session_cannot_authorize_another(server) -> None:
    client = TestClient(server.app)  # not used as a context manager: no lifespan, no tracing
    shopper = client.post("/sessions", json={"user_id": 1, "role": "shopper"}).json()
    merchant = client.post("/sessions", json={"user_id": 9002, "role": "merchant"}).json()

    response = client.post(
        f"/sessions/{shopper['session_id']}/messages",
        json={"message": "Show my recent orders."},
        headers={"Authorization": f"Bearer {merchant['token']}"},
    )

    # Rejected by _authorize before the agent runs, so no model call is made.
    assert response.status_code == 403


@pytest.mark.parametrize(
    ("result", "denied"),
    [
        ({"ok": False, "error": "permission_denied", "reason": "not your order"}, True),
        ({"ok": True, "order": {}}, False),
    ],
)
def test_tool_span_records_identity_and_permission_decision(result, denied) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    with provider.get_tracer("test").start_as_current_span("get_order"):
        record_tool_result(AuthContext(user_id=9002, role="merchant", store_id=2), result)

    attrs = exporter.get_finished_spans()[0].attributes
    assert attrs["cartwheel.user_role"] == "merchant"
    assert attrs["cartwheel.user_id"] == "9002"
    assert attrs["cartwheel.store_id"] == "2"
    assert attrs["cartwheel.permission_denied"] is denied
    assert ("cartwheel.permission_denied.reason" in attrs) is denied
