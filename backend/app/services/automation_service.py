"""Scheduled library automation (M6).

The full chain is implemented in Task 3; this placeholder keeps the scheduler
importable between tasks.
"""

from typing import Any

from app.core.config import Settings
from app.db.session import Database


async def run_library_once(
    database: Database,
    *,
    library_id: str,
    runner: Any,
    apply_manager: Any,
    settings: Settings,
) -> str | None:
    raise NotImplementedError
