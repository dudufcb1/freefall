"""El mapa del escritorio que acompaña cada instrucción: en qué monitor está
trabajando el agente y qué ventanas hay abiertas en cada uno, para que primero
se ubique y vaya a lo que ya está abierto en vez de buscarlo a ciegas.
"""

from __future__ import annotations

from dataclasses import dataclass

import gi

gi.require_version("Wnck", "3.0")
from gi.repository import Wnck  # noqa: E402

MAX_WINDOWS = 15


@dataclass(frozen=True)
class Display:
    """Un monitor con el mismo número que usa el cliente (id de `ready`)."""

    id: int
    x: float
    y: float
    width: float
    height: float

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px < self.x + self.width and self.y <= py < self.y + self.height


@dataclass(frozen=True)
class WindowInfo:
    app: str
    title: str
    display: int  # 0 si no cae en ningún monitor
    active: bool
    minimized: bool


def describe_display(d: Display, displays: list[Display]) -> str:
    """'monitor 2 (derecha, 1600×900)': el número y dónde queda respecto a los otros."""
    if len(displays) < 2:
        side = "único"
    else:
        xs = sorted(x.x for x in displays)
        side = "izquierda" if d.x == xs[0] else ("derecha" if d.x == xs[-1] else "centro")
    return f"monitor {d.id} ({side}, {int(d.width)}×{int(d.height)})"


def open_windows(displays: list[Display], skip_titles: tuple[str, ...] = ("Freefall",)) -> list[WindowInfo]:
    """Las ventanas de la barra de tareas, de la de enfrente a la de atrás."""
    screen = Wnck.Screen.get_default()
    if screen is None:
        return []
    screen.force_update()
    active = screen.get_active_window()
    out: list[WindowInfo] = []
    for w in reversed(screen.get_windows_stacked() or []):
        if w.is_skip_tasklist() or w.get_name() in skip_titles:
            continue
        x, y, width, height = w.get_geometry()
        cx, cy = x + width / 2, y + height / 2
        display = next((d.id for d in displays if d.contains(cx, cy)), 0)
        app = w.get_class_group_name() or (w.get_application().get_name() if w.get_application() else "")
        out.append(WindowInfo(app or "?", w.get_name() or "", display, w == active, w.is_minimized()))
    return out[:MAX_WINDOWS]


def context_block(
    working: Display | None,
    displays: list[Display],
    windows: list[WindowInfo],
    acting: bool,
) -> str:
    """El texto que se antepone a la instrucción."""
    lines = ["[Contexto del escritorio, para ubicarte antes de responder]"]
    if working is not None:
        lines.append(f"Estás viendo el {describe_display(working, displays)}; la captura es de ese monitor.")
    if windows:
        lines.append("Ventanas abiertas, de la de enfrente a la de atrás:")
        for w in windows:
            where = f"monitor {w.display}" if w.display else "fuera de pantalla"
            flags = " (al frente)" if w.active else (" (minimizada)" if w.minimized else "")
            lines.append(f"- {where}: {w.app} — «{w.title[:90]}»{flags}")
    if acting:
        lines.append(
            "Antes de buscar algo, revisa esta lista: si ya está abierto, ve a esa ventana con "
            'open "Nombre de la app"; en Chrome busca la pestaña con ctrl+shift+a en vez de abrir otra. '
            "Si no sabes dónde está algo, pregúntame con say en vez de buscar a ciegas."
        )
    else:
        lines.append(
            "Si lo que pregunto está en otra ventana o en el otro monitor, dímelo en la respuesta en vez de adivinar."
        )
    return "\n".join(lines)
