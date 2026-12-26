import os
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from helpers import book, room


@contextmanager
def server(db):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen(["bash", "run.sh"], cwd=Path(__file__).parents[1],
                         env={**os.environ, "PORT": str(port), "FG_DB_PATH": str(db)})
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}") as client:
            for _ in range(200):
                try:
                    client.get("/rooms")
                    break
                except httpx.TransportError:
                    time.sleep(.05)
            yield client
    finally:
        p.terminate()
        p.wait()


def test_data_survives_a_server_restart(tmp_path):
    with server(tmp_path / "p.db") as client:
        r = room(client)
        b = book(client, r).json()["id"]
    with server(tmp_path / "p.db") as client:
        assert client.get(f"/rooms/{r}").status_code == 200
        assert client.get(f"/bookings/{b}").status_code == 200
