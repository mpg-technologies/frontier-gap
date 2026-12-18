"""Choose the store for the active settings."""
import os

from refapp.config import Settings
from refapp.sqlite_store import SqliteStore
from refapp.store import MemoryStore, Store


def make_store(settings: Settings) -> Store:
    if settings.has("CR2"):
        return SqliteStore(os.environ["FG_DB_PATH"])
    return MemoryStore()
