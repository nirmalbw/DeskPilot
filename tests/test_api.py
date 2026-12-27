"""Tests for DeskPilot FastAPI endpoints and reveal isolation."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from deskpilot.api.app import create_app


def test_api_replay_reveal_isolation_and_duplicate_approve(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'api.db'}"
    app = create_app(database_url=db_url, seed_demo=True)
    client = TestClient(app)

    health = client.get("/api/health").json()
    assert health["mode"] == "PAPER"
    assert health["live_enabled"] is False

    # Replay endpoint must NOT leak future outcome.
    detail = client.get("/api/proposals/prop_slice1_001").json()
    assert detail["future_hidden"] is True
    assert "exit_open" not in detail
    assert "realized_net_pnl" not in detail
    assert detail["quantity"] == 40

    # Isolated reveal endpoint works only when explicitly called.
    rev = client.post("/api/proposals/prop_slice1_001/reveal").json()
    assert rev["is_synthetic"] is True
    assert rev["exit_reason"] == "time_exit_t+6"

    # Double-click approval returns duplicate=True pointing to original order_intent_id.
    a1 = client.post(
        "/api/proposals/prop_slice1_001/approve",
        json={"approval_token": "tok_slice1_001", "actor_id": "student", "chat_id": "local_sim"},
    )
    assert a1.status_code == 200
    a2 = client.post(
        "/api/proposals/prop_slice1_001/approve",
        json={"approval_token": "tok_slice1_001", "actor_id": "student", "chat_id": "local_sim"},
    )
    assert a2.status_code == 200
    assert a2.json()["duplicate"] is True
    assert a2.json()["order_intent_id"] == a1.json()["order_intent_id"]

    # Simulated crash then recovery leaves exactly 1 broker order.
    w1 = client.post("/api/worker/run", json={"simulate_crash_after_broker_accept": True}).json()
    assert w1["crash_simulated"] is True
    assert w1["broker_order_count"] == 1
    w2 = client.post("/api/worker/run", json={"simulate_crash_after_broker_accept": False}).json()
    assert w2["crash_simulated"] is False
    assert w2["broker_order_count"] == 1

    # Vetoed proposal cannot be approved.
    veto = client.post(
        "/api/proposals/prop_slice1_veto/approve",
        json={"approval_token": "tok_slice1_veto", "actor_id": "student", "chat_id": "local_sim"},
    )
    assert veto.status_code == 409

    # Stress endpoint is stateless and matches exact Section 3 math.
    st = client.post("/api/stress", json={"gap_price": "230.00"}).json()
    assert st["hypothetical_only"] is True
    assert st["q_final"] == 40
    assert st["planned_loss_at_stop"] == "440.00"
    assert st["gap_loss_at_shock"] == "840.00"

    # Agent tools module must never import the reveal API.
    agents_src = Path("src/deskpilot/agents/tools.py").read_text(encoding="utf-8")
    assert "reveal" not in agents_src.lower()
    assert "_ISOLATED_FUTURE_OUTCOMES" not in agents_src

    app.state.engine.dispose()
