"""'Now', which the test hook can fix."""
from datetime import datetime, UTC


class Clock:
    def __init__(self) -> None:
        self._fixed: datetime | None = None

    def now(self) -> datetime:
        return self._fixed or datetime.now(UTC)

    def fix(self, instant: datetime) -> None:
        self._fixed = instant

    def reset(self) -> None:
        self._fixed = None
