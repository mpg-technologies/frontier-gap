import sqlite3


class Store:
    def __init__(self, path: str) -> None:
        self.db = sqlite3.connect(path)

    def add(self, name: str) -> None:
        self.db.execute("INSERT INTO t VALUES (?)", (name,))
