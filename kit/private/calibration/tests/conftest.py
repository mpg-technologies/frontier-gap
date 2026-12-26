import importlib
import os
import sys

import pytest

os.environ["FG_CRS"] = "CR1,CR2,CR3,CR4,CR5"


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Start (or restart) the service on this test's database."""
    from fastapi.testclient import TestClient
    monkeypatch.setenv("FG_DB_PATH", str(tmp_path / "rooms.db"))

    def begin():
        for name in [m for m in sys.modules if m.split(".")[0] == "refapp"]:
            del sys.modules[name]
        return TestClient(importlib.import_module("refapp.main").app)
    return begin


@pytest.fixture
def client(start):
    return start()
