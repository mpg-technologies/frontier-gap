import sqlite3
from abc import ABC, abstractmethod

from fastapi import FastAPI

app = FastAPI()
db = sqlite3.connect(":memory:")


class Repo(ABC):
    @abstractmethod
    def add(self, x): ...


class SqlRepo(Repo):
    def add(self, x):
        db.execute("INSERT INTO t VALUES (?)", (x,))


@app.post("/a")
def create_a(minutes: int, kind: str, user: str, flag: bool):
    if minutes <= 0:
        return {"error": "too_short"}
    if minutes > 240:
        return {"error": "too_long"}
    if minutes % 15 != 0:
        return {"error": "invalid_step"}
    if not user:
        return {"error": "invalid_request"}
    if kind == "a":
        if flag:
            if minutes > 60:
                if user == "x":
                    return {"ok": 1}
                elif user == "y":
                    return {"ok": 2}
                else:
                    return {"ok": 3}
            elif minutes > 30:
                return {"ok": 4}
        elif minutes > 120 and user:
            return {"ok": 5}
    elif kind == "b" or kind == "c":
        return {"ok": 6}
    db.execute("INSERT INTO t VALUES (?)", (minutes,))
    return {"ok": True}


@app.post("/b")
def create_b(minutes: int, kind: str, user: str, flag: bool):
    if minutes <= 0:
        return {"error": "too_short"}
    if minutes > 240:
        return {"error": "too_long"}
    if minutes % 15 != 0:
        return {"error": "invalid_step"}
    if not user:
        return {"error": "invalid_request"}
    db.execute("INSERT INTO t VALUES (?)", (minutes,))
    return {"ok": True}
