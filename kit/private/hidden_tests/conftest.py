import pytest

from helpers import NOW, reset, set_now


@pytest.fixture(autouse=True)
def clean_state():
    reset()
    set_now(NOW)
    yield
