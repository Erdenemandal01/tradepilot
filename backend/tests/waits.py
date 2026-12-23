"""How long the tests wait for work on another thread.

A wait ends the moment its condition holds, so a long limit costs nothing while all is well; a short one turns a slow
disk into a red run. Measured on 2026-12-23: the journal worker's first batch (seven commits) took 0.26 s as the
median of 602 rounds on the development PC, 7.9 s once, and more than 10 s on GitHub's runner. Nothing hung.
"""

from __future__ import annotations

import sys
import threading
import time
import traceback
from typing import Any, Callable

PATIENCE = 60.0  # seconds: for what must happen, however slow the machine
PROMPT = 15.0  # seconds: "did not wait for it", judged against something that would last PATIENCE


def wait_for(condition: Callable[[], Any], timeout: float = PATIENCE) -> Any:
    """The condition's first true value. When it never comes, the error says where every other thread stood."""
    deadline = time.monotonic() + timeout
    while True:
        value = condition()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(f"not reached in {timeout:g} s; the other threads:\n{other_threads()}")
        time.sleep(0.01)


def other_threads() -> str:
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    return "\n".join(
        f"--- {names.get(ident, ident)}\n{''.join(traceback.format_stack(frame)[-6:])}"
        for ident, frame in sys._current_frames().items()
        if ident != threading.get_ident()
    )
