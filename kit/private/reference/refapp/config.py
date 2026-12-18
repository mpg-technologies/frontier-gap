"""Settings that change with the active change requests (FG_CRS)."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    step: int
    min_duration: int
    max_duration: int
    crs: frozenset[str]

    def has(self, cr: str) -> bool:
        return cr in self.crs


def load() -> Settings:
    crs = frozenset(c for c in os.environ.get("FG_CRS", "").split(",") if c)
    if "CR1" in crs:
        return Settings(10, 10, 180, crs)
    return Settings(15, 15, 240, crs)


SETTINGS = load()
