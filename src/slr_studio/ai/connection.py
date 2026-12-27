"""Tells whoever listens that calls stopped reaching the model, or do again.

No call is made to find out: this only passes on what the review's own calls
ran into. Listeners are called on the thread that made the call.
"""

from __future__ import annotations

from typing import Callable

__all__ = ["listeners", "reached", "report"]

listeners: list[Callable[[bool], None]] = []

#: False from a lost call until one gets through.
reached = True


def report(now: bool) -> None:
    global reached
    reached = now
    for listener in list(listeners):
        try:
            listener(now)
        except Exception:  # a closed window must not end a run
            continue
