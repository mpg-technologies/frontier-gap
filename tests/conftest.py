"""Tests run without the private kit (kit/private, a submodule of a private repo): the simulated user's answer
sheet and the change requests come from placeholders in tests/fixtures/private. Tests of the real private content
are marked ``needs_private`` and skipped when it is absent."""
from pathlib import Path

import pytest

import fg
import httpx

from fg.eval import doctor, served, simuser, steps

FIXTURE_PRIVATE = Path(__file__).parent / "fixtures" / "private"
needs_private = pytest.mark.skipif(not fg.has_private(), reason=fg.PRIVATE_MISSING)


@pytest.fixture(autouse=True)
def no_generation_lookups(monkeypatch):
    """The score step looks generations up on OpenRouter; tests answer "not found" offline, without waiting."""
    monkeypatch.setattr(served, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(404)))
    monkeypatch.setattr(served, "WAIT_S", 0.0)


@pytest.fixture(autouse=True)
def placeholder_private(monkeypatch):
    monkeypatch.setattr(simuser, "ANSWERS_MD", FIXTURE_PRIVATE / "task" / "answers.md")
    monkeypatch.setattr(steps, "CHANGES", FIXTURE_PRIVATE / "task" / "changes")
    # the placeholders stand in for the private kit, so the CLI guard and doctor see it as present
    monkeypatch.setattr(fg, "has_private", lambda: True)
    monkeypatch.setattr(doctor, "has_private", lambda: True)
