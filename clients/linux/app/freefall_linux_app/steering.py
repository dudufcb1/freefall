"""Corregir sobre la marcha: lo que el usuario dice mientras el agente trabaja
(o poco después de que una tarea se cortó sin terminar) es una aclaración de
esa misma tarea, no una nueva. El cerebro solo recuerda tareas terminadas, así
que sin esto "ya está abierto en mi navegador" llegaba sin la orden original.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

# Tras cortarse una tarea sin terminar, cuánto tiempo lo siguiente la continúa.
FOLLOW_UP_S = 90.0
MAX_CLARIFICATIONS = 4


@dataclass
class Steering:
    root: str | None = None
    clarifications: list[str] = field(default_factory=list)
    active: bool = False
    ended_at: float = 0.0
    finished: bool = False

    def compose(self, text: str, now: float | None = None) -> str:
        """El texto que se manda al cerebro: la orden sola si es nueva, o la
        orden original con sus aclaraciones si continúa la anterior."""
        now = time.monotonic() if now is None else now
        continues = self.root is not None and (
            self.active or (not self.finished and now - self.ended_at <= FOLLOW_UP_S)
        )
        if not continues:
            self.root, self.clarifications = text, []
            return text
        self.clarifications = (self.clarifications + [text])[-MAX_CLARIFICATIONS:]
        lines = "\n".join(f"- {c}" for c in self.clarifications)
        return f"{self.root}\nAclaraciones del usuario mientras lo hacías (la última manda):\n{lines}"

    def task(self, state: str, now: float | None = None) -> None:
        """Lo que reporta el cerebro de la tarea: activa, terminada o detenida."""
        now = time.monotonic() if now is None else now
        if state in ("active", "queued"):
            self.active = True
            return
        self.active = False
        self.ended_at = now
        self.finished = state == "done"

    def current(self, now: float | None = None) -> str | None:
        """La orden que sigue abierta (en curso o cortada hace poco), si hay."""
        now = time.monotonic() if now is None else now
        if self.root is None:
            return None
        if self.active or (not self.finished and now - self.ended_at <= FOLLOW_UP_S):
            return self.root
        return None

    def reset(self) -> None:
        """El usuario detuvo todo: lo siguiente es una tarea nueva."""
        self.root, self.clarifications, self.active, self.finished = None, [], False, True
