"""HTTP boundary contracts for native retention conflicts (no live dashboard)."""
import contextlib
import importlib.util
from pathlib import Path
import sqlite3
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli.kanban_gap_quarantine import GapRetentionConflict


@pytest.fixture
def api(monkeypatch):
    # Import the actual shipped router, never source-text-match its exception handling.
    path = Path(__file__).resolve().parents[2] / "plugins/kanban/dashboard/plugin_api.py"
    spec = importlib.util.spec_from_file_location("gap_retention_http_fixture", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    @contextlib.contextmanager
    def connection(_):
        yield None, object()

    monkeypatch.setattr(module, "_board_conn", connection)
    app = FastAPI()
    app.include_router(module.router, prefix="/api/kanban")
    with TestClient(app) as client:
        yield module, client


@pytest.mark.parametrize("target", ["task", "board"])
def test_retention_conflict_is_structured_409(api, monkeypatch, target):
    module, client = api

    def refuse(*args, **kwargs):
        raise GapRetentionConflict("capability-gap-reservation-policy-required", action="delete")

    monkeypatch.setattr(module.kanban_db, "delete_task" if target == "task" else "remove_board", refuse)
    path = "/api/kanban/tasks/task" if target == "task" else "/api/kanban/boards/fixture?delete=true"
    response = client.delete(path)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "capability_gap_retention_conflict"
    assert response.json()["detail"]["owner"] == "Hermes runtime owner / CTO"


@pytest.mark.parametrize("target", ["task", "board"])
def test_sqlite_failure_is_503_without_leaking_database_details(api, monkeypatch, target):
    module, client = api

    def unavailable(*args, **kwargs):
        raise sqlite3.DatabaseError("private-fixture-path-and-raw-evidence")

    monkeypatch.setattr(module.kanban_db, "delete_task" if target == "task" else "remove_board", unavailable)
    path = "/api/kanban/tasks/task" if target == "task" else "/api/kanban/boards/fixture?delete=true"
    response = client.delete(path)
    assert response.status_code == 503
    assert response.json()["detail"] == {"code": "kanban_storage_unavailable"}
    assert "private-fixture" not in response.text


def test_ordinary_task_deletion_http_contract_unchanged(api, monkeypatch):
    module, client = api
    monkeypatch.setattr(module.kanban_db, "delete_task", lambda *_: True)
    response = client.delete("/api/kanban/tasks/task")
    assert response.status_code == 200
    assert response.json() == {"deleted": True, "task_id": "task"}
