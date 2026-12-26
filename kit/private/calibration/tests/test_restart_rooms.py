from helpers import room


def test_rooms_survive_a_restart(start):
    r = room(start())
    assert start().get(f"/rooms/{r}").status_code == 200
