from helpers import book, room


def test_ten_minutes_is_allowed(client):
    assert book(client, room(client), duration_minutes=10).status_code == 201
