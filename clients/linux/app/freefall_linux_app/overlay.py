"""La capa transparente sobre todo el escritorio: los dibujos del agente
(recuadros, flechas, tinta, tarjetas, la respuesta escrita) y el anillo que
marca dónde va a actuar.

Es una ventana sin foco y sin zona de clic: el ratón y el teclado la atraviesan
y llegan a la app de abajo. Los dibujos sin `keep` se desvanecen a los pocos
segundos; la tinta se traza al ritmo que pidió el modelo.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango, PangoCairo  # noqa: E402

from . import markup  # noqa: E402
from .draw_lines import Clear, Erase, Shape  # noqa: E402

FADE_AFTER_S = 6.0
FADE_S = 0.6
ACT_RING_S = 0.9
MAX_DRAWINGS = 24
FONT = "Sans"
CARD_WIDTH = 360
ANSWER_WIDTH = 460


@dataclass
class Drawing:
    shape: Shape
    born: float = field(default_factory=time.monotonic)

    def alpha(self, now: float) -> float:
        if self.shape.keep:
            return 1.0
        age = now - self.born
        if age < FADE_AFTER_S:
            return 1.0
        return max(0.0, 1.0 - (age - FADE_AFTER_S) / FADE_S)

    def ink_progress(self, now: float) -> float:
        """Qué fracción del trazo ya se dibujó (pen, marker, stroke)."""
        if self.shape.verb not in ("pen", "marker", "stroke"):
            return 1.0
        total = path_length(self.shape.points)
        if total <= 0:
            return 1.0
        return min(1.0, (now - self.born) * self.shape.speed / total)


def path_length(points: tuple[tuple[float, float], ...]) -> float:
    return sum(math.dist(a, b) for a, b in zip(points, points[1:]))


def rgba(color: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
    """`#RRGGBB` o `#RRGGBBAA` a componentes de 0 a 1, multiplicando la opacidad."""
    h = color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))
    a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
    return r, g, b, a * alpha


class Overlay(Gtk.Window):  # type: ignore[misc]  # PyGObject no trae tipos para mypy
    def __init__(self, answer_anchor_y: float = 76.0) -> None:
        super().__init__(type=Gtk.WindowType.POPUP)
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)
        self.set_app_paintable(True)
        self.move(0, 0)
        self.resize(screen.get_width(), screen.get_height())
        self.answer_anchor_y = answer_anchor_y
        # Centro horizontal de la tarjeta sin lugar propio: debajo de la barra,
        # en su monitor (centrar en toda la pantalla la partía entre dos monitores).
        self.answer_center_x: float | None = None
        self.drawings: list[Drawing] = []
        self.act: tuple[float, float, float] | None = None  # x, y, cuándo
        self._ticking = False
        self.connect("draw", self._on_draw)
        self.connect("realize", self._click_through)

    def _click_through(self, _w: Gtk.Widget) -> None:
        self.input_shape_combine_region(cairo.Region(cairo.RectangleInt(0, 0, 0, 0)))

    # ------------------------------------------------------------ entrada

    def apply(self, item: Shape | Erase | Clear) -> None:
        if isinstance(item, Clear):
            self.drawings.clear()
        elif isinstance(item, Erase):
            self.drawings = [d for d in self.drawings if not _erased(d.shape, item)]
        else:
            if item.id:
                self.drawings = [d for d in self.drawings if d.shape.id != item.id]
            self.drawings.append(Drawing(item))
            if len(self.drawings) > MAX_DRAWINGS:
                oldest = next((d for d in self.drawings if not d.shape.keep), self.drawings[0])
                self.drawings.remove(oldest)
        self._kick()

    def show_act(self, x: float, y: float) -> None:
        self.act = (x, y, time.monotonic())
        self._kick()

    def clear(self) -> None:
        self.drawings.clear()
        self.act = None
        self.queue_draw()

    # ------------------------------------------------------------ animación

    def _kick(self) -> None:
        self.queue_draw()
        if not self._ticking:
            self._ticking = True
            GLib.timeout_add(16, self._tick)

    def _tick(self) -> bool:
        now = time.monotonic()
        self.drawings = [d for d in self.drawings if d.alpha(now) > 0]
        if self.act and now - self.act[2] > ACT_RING_S:
            self.act = None
        self.queue_draw()
        busy = self.act is not None or any(not d.shape.keep for d in self.drawings)
        busy = busy or any(d.ink_progress(now) < 1 for d in self.drawings)
        self._ticking = busy
        return busy

    # ------------------------------------------------------------ pintura

    def _on_draw(self, _w: Gtk.Widget, cr: cairo.Context[cairo.Surface]) -> bool:
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        now = time.monotonic()
        for d in self.drawings:
            self._paint(cr, d, now)
        if self.act:
            self._paint_act(cr, now)
        return True

    def _paint(self, cr: cairo.Context[cairo.Surface], d: Drawing, now: float) -> None:
        s, a = d.shape, d.alpha(now)
        cr.save()
        cr.set_line_width(s.width)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_source_rgba(*rgba(s.color, a))
        v = s.verb
        if v == "box" and s.points:
            (x, y), (w, h) = s.points[0], s.size
            _round_rect(cr, x, y, w, h, 8)
            cr.stroke()
            self._caption(cr, s, x, y + h + 8, a)
        elif v in ("circle", "ellipse") and s.points:
            x, y = s.points[0]
            rx, ry = (s.radius, s.radius) if v == "circle" else (s.size[0] / 2, s.size[1] / 2)
            cx, cy = (x, y) if v == "circle" else (x + rx, y + ry)
            cr.save()
            cr.translate(cx, cy)
            cr.scale(max(rx, 1), max(ry, 1))
            cr.arc(0, 0, 1, 0, 2 * math.pi)
            cr.restore()
            cr.stroke()
            self._caption(cr, s, cx - rx, cy + ry + 8, a)
        elif v in ("line", "arrow") and len(s.points) >= 2:
            _arrow(cr, s.points[0], s.points[1], v == "arrow", s.straight or v == "line", s.width)
            self._caption(cr, s, s.points[0][0], s.points[0][1] + 10, a)
        elif v in ("pen", "marker", "stroke") and len(s.points) >= 2:
            if v == "marker":
                cr.set_source_rgba(*rgba(s.color, a * 0.45))
            _partial_path(cr, s.points, d.ink_progress(now))
            cr.stroke()
        elif v == "step" and s.points:
            self._step(cr, s, a)
        elif v == "point" and s.points:
            self._point(cr, s, a, now - d.born)
        elif v == "label" and s.points:
            self._pill(cr, s.text, *s.points[0], s.color, a)
        elif v == "text" and s.points:
            self._halo_text(cr, s.text, *s.points[0], a)
        elif v in ("card", "answer"):
            self._card(cr, s, a)
        cr.restore()

    def _paint_act(self, cr: cairo.Context[cairo.Surface], now: float) -> None:
        """El anillo que se cierra sobre el punto donde el agente va a actuar."""
        assert self.act is not None
        x, y, t0 = self.act
        k = min(1.0, (now - t0) / ACT_RING_S)
        r = 26 * (1 - k) + 9
        cr.set_source_rgba(0.04, 0.52, 1.0, 0.9 * (1 - k * 0.6))
        cr.set_line_width(3)
        cr.arc(x, y, r, 0, 2 * math.pi)
        cr.stroke()
        cr.set_source_rgba(0.04, 0.52, 1.0, 0.35 * (1 - k))
        cr.arc(x, y, 6, 0, 2 * math.pi)
        cr.fill()

    def _layout(self, cr: cairo.Context[cairo.Surface], text: str, size: int, width: int | None) -> Pango.Layout:
        layout = PangoCairo.create_layout(cr)
        layout.set_font_description(Pango.FontDescription(f"{FONT} {size}"))
        if width:
            layout.set_width(width * Pango.SCALE)
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
        layout.set_markup(text, -1)
        return layout

    def _pill(self, cr: cairo.Context[cairo.Surface], text: str, x: float, y: float, color: str, a: float) -> None:
        if not text:
            return
        layout = self._layout(cr, GLib.markup_escape_text(text), 11, None)
        w, h = (n / Pango.SCALE for n in layout.get_size())
        _round_rect(cr, x, y, w + 20, h + 10, (h + 10) / 2)
        cr.set_source_rgba(*rgba(color, a * 0.95))
        cr.fill()
        cr.set_source_rgba(1, 1, 1, a)
        cr.move_to(x + 10, y + 5)
        PangoCairo.show_layout(cr, layout)

    def _caption(self, cr: cairo.Context[cairo.Surface], s: Shape, x: float, y: float, a: float) -> None:
        self._pill(cr, s.text, x, y, s.color, a)

    def _halo_text(self, cr: cairo.Context[cairo.Surface], text: str, x: float, y: float, a: float) -> None:
        layout = self._layout(cr, GLib.markup_escape_text(text), 13, 520)
        cr.move_to(x, y)
        PangoCairo.layout_path(cr, layout)
        cr.set_source_rgba(0, 0, 0, a * 0.75)
        cr.set_line_width(4)
        cr.stroke()
        cr.move_to(x, y)
        cr.set_source_rgba(1, 1, 1, a)
        PangoCairo.show_layout(cr, layout)

    def _step(self, cr: cairo.Context[cairo.Surface], s: Shape, a: float) -> None:
        x, y = s.points[0]
        cr.arc(x, y, 14, 0, 2 * math.pi)
        cr.set_source_rgba(*rgba(s.color, a))
        cr.fill()
        layout = self._layout(cr, f"<b>{s.step}</b>", 11, None)
        w, h = (n / Pango.SCALE for n in layout.get_size())
        cr.set_source_rgba(1, 1, 1, a)
        cr.move_to(x - w / 2, y - h / 2)
        PangoCairo.show_layout(cr, layout)
        self._pill(cr, s.text, x + 20, y - 11, s.color, a)

    def _point(self, cr: cairo.Context[cairo.Surface], s: Shape, a: float, age: float) -> None:
        x, y = s.points[0]
        pulse = 0.5 + 0.5 * math.sin(age * 5)
        cr.set_source_rgba(*rgba(s.color, a * (0.25 + 0.2 * pulse)))
        cr.arc(x, y, 18 + 6 * pulse, 0, 2 * math.pi)
        cr.fill()
        cr.set_source_rgba(*rgba(s.color, a))
        cr.arc(x, y, 7, 0, 2 * math.pi)
        cr.fill()
        self._pill(cr, s.text, x + 18, y + 12, s.color, a)

    def _card(self, cr: cairo.Context[cairo.Surface], s: Shape, a: float) -> None:
        """Tarjeta oscura translúcida con el texto; la respuesta lleva markdown."""
        answer = s.verb == "answer"
        width = ANSWER_WIDTH if answer else CARD_WIDTH
        text = markup.from_markdown(s.text) if answer else GLib.markup_escape_text(s.text)
        layout = self._layout(cr, text, 12, width - 36)
        _, h = (n / Pango.SCALE for n in layout.get_size())
        if s.points:
            x, y = s.points[0]
        else:
            center = self.answer_center_x if self.answer_center_x is not None else self.get_screen().get_width() / 2
            x = center - width / 2
            y = self.answer_anchor_y
        x, y = _inside_monitor(x, y, width, h + 32)
        # Papel claro como la barra, con sombra para leerse sobre cualquier fondo.
        _round_rect(cr, x + 2, y + 4, width, h + 32, 16)
        cr.set_source_rgba(0.16, 0.14, 0.12, 0.10 * a)
        cr.fill()
        _round_rect(cr, x, y, width, h + 32, 16)
        cr.set_source_rgba(0.984, 0.980, 0.969, 0.97 * a)
        cr.fill_preserve()
        cr.set_source_rgba(0.16, 0.14, 0.12, 0.14 * a)
        cr.set_line_width(1)
        cr.stroke()
        cr.set_source_rgba(0.17, 0.16, 0.16, a)
        cr.move_to(x + 18, y + 16)
        PangoCairo.show_layout(cr, layout)


def _inside_monitor(x: float, y: float, width: float, height: float) -> tuple[float, float]:
    """Recorre la tarjeta para que quede entera dentro del monitor donde cae
    su esquina: nunca partida entre dos monitores ni cortada en la orilla."""
    display = Gdk.Display.get_default()
    if display is None:
        return x, y
    monitor = display.get_monitor_at_point(int(x + 1), int(y + 1)) or display.get_primary_monitor()
    if monitor is None:
        return x, y
    geo = monitor.get_geometry()
    margin = 8
    x = min(max(x, geo.x + margin), geo.x + geo.width - width - margin)
    y = min(max(y, geo.y + margin), geo.y + geo.height - height - margin)
    return x, y


def _erased(s: Shape, e: Erase) -> bool:
    if e.id is not None:
        return s.id == e.id
    if e.rect is None or not s.points:
        return False
    x, y, w, h = e.rect
    px, py = s.points[0]
    return x <= px <= x + w and y <= py <= y + h


def _round_rect(cr: cairo.Context[cairo.Surface], x: float, y: float, w: float, h: float, r: float) -> None:
    r = max(0.0, min(r, w / 2, h / 2))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _arrow(
    cr: cairo.Context[cairo.Surface],
    a: tuple[float, float],
    b: tuple[float, float],
    head: bool,
    straight: bool,
    width: float,
) -> None:
    """Línea o flecha; curva suave salvo que se pida recta."""
    (x1, y1), (x2, y2) = a, b
    cr.move_to(x1, y1)
    angle_from = (x1, y1)
    if straight:
        cr.line_to(x2, y2)
    else:
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        nx, ny = -(y2 - y1) * 0.18, (x2 - x1) * 0.18
        cx, cy = mx + nx, my + ny
        cr.curve_to(cx, cy, cx, cy, x2, y2)
        angle_from = (cx, cy)
    cr.stroke()
    if head:
        ang = math.atan2(y2 - angle_from[1], x2 - angle_from[0])
        size = 10 + width * 2
        cr.move_to(x2, y2)
        cr.line_to(x2 - size * math.cos(ang - 0.45), y2 - size * math.sin(ang - 0.45))
        cr.line_to(x2 - size * math.cos(ang + 0.45), y2 - size * math.sin(ang + 0.45))
        cr.close_path()
        cr.fill()


def _partial_path(cr: cairo.Context[cairo.Surface], pts: tuple[tuple[float, float], ...], progress: float) -> None:
    """El trazo hasta `progress` de su largo total (la tinta que se va dibujando)."""
    budget = path_length(pts) * progress
    cr.move_to(*pts[0])
    for p, q in zip(pts, pts[1:]):
        seg = math.dist(p, q)
        if seg >= budget:
            k = budget / seg if seg else 1
            cr.line_to(p[0] + (q[0] - p[0]) * k, p[1] + (q[1] - p[1]) * k)
            return
        cr.line_to(*q)
        budget -= seg
