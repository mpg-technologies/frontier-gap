import os

import httpx
import pytest

BASE = os.environ["FG_BASE_URL"]


def test_ping():
    assert httpx.get(f"{BASE}/ping").json() == {"pong": True}


@pytest.mark.tag("extra")
def test_ping_again():
    expected = False if os.environ.get("FG_TINY_FAIL") else True
    assert httpx.get(f"{BASE}/ping").json()["pong"] is expected
