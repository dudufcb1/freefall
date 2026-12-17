"""¿La frase iba para el agente? La misma pregunta (`addressed_to_agent`) que
el cerebro le hace al decisor en su propio modo de voz, para que una plática
con alguien más o un comentario al aire no se vuelvan una tarea.

Corre dentro del loop de asyncio del hilo de voz. Si el decisor no contesta,
la frase pasa: es preferible una orden de más que perder una que sí era.
"""

from __future__ import annotations

import asyncio

from freefall.config import load_config
from freefall.decide import base as dq
from freefall.decide import get_decider
from freefall.decide.base import Decider

TIMEOUT_S = 3.0


def judge_text(text: str, context: str) -> str:
    """Lo que ve el decisor: el contexto del asistente y la frase. Le aclara que
    una corrección o un detalle de lo que ya pidió también va para el asistente."""
    if not context.strip():
        return text
    return (
        f"Contexto del asistente de computadora:\n{context.strip()}\n\n"
        "Una aclaración, corrección o detalle sobre ese objetivo o esa tarea también "
        "va dirigida al asistente, aunque no sea una orden completa.\n\n"
        f"Lo que acaba de decir el usuario: «{text}»"
    )


class Judge:
    def __init__(self) -> None:
        cfg = load_config()
        self.decider: Decider | None
        try:
            self.decider = get_decider(cfg.decider, cfg)
        except ValueError:
            self.decider = None

    async def addressed(self, text: str, context: str = "") -> float | None:
        """Probabilidad de que `text` sea una instrucción para el agente; None
        si no se pudo saber. `context` (objetivo y tarea en curso) evita
        descartar una aclaración que solo tiene sentido junto a lo que se pidió."""
        if self.decider is None:
            return None
        try:
            async with asyncio.timeout(TIMEOUT_S):
                answers = await self.decider.decide([dq.addressed_to_agent()], text=judge_text(text, context))
        except Exception:  # cualquier falla del decisor deja pasar la frase
            return None
        probs = [a.probability for a in answers if a.probability is not None]
        return probs[0] if probs else None
