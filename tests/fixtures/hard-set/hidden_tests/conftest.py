import pytest

from helpers import NOW, leave_upgraded, reset, set_now


@pytest.fixture(autouse=True)
def clean_state():
    reset()
    set_now(NOW)
    yield
    leave_upgraded()
