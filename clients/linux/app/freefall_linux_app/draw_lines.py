"""Líneas de dibujo del cerebro (formato canónico de `freefall.draw.format_line`)
convertidas a figuras en coordenadas de la pantalla.

El cerebro manda los dibujos en pixeles del cuadro que vio el modelo; el
cliente agrega la región global que mostraba ese cuadro y su tamaño, y aquí se
pasan a pixeles del escritorio. Las referencias a elementos (`#N`) solo
existen en modo privado, así que en pantalla completa se ignoran.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

Point = tuple[float, float]

COLORS: dict[str, str] = {
    "red": "#ff453a",
    "orange": "#ff9f0a",
    "yellow": "#ffd60a",
    "green": "#30d158",
    "mint": "#63e6e2",
    "teal": "#40c8e0",
    "cyan": "#64d2ff",
    "blue": "#0a84ff",
    "indigo": "#5e5ce6",
    "purple": "#bf5af2",
    "pink": "#ff375f",
    "brown": "#ac8e68",
    "gray": "#98989d",
    "white": "#ffffff",
    "black": "#000000",
}
DEFAULT_COLOR = "#ff9f0a"
SPEED_PRESETS = {"slow": 300.0, "normal": 700.0, "fast": 1600.0}
SHAPE_VERBS = {
    "box",
    "highlight",
    "circle",
    "ellipse",
    "line",
    "arrow",
    "stroke",
    "step",
    "label",
    "card",
    "text",
    "pen",
    "marker",
    "answer",
    "point",
}


@dataclass(frozen=True)
class Mapping:
    """Qué parte del escritorio (x, y, ancho, alto) mostraba un cuadro de cierto tamaño."""

    region: tuple[float, float, float, float]
    frame: tuple[int, int]

    def point(self, px: float, py: float) -> Point:
        """Pixel del cuadro a punto del escritorio (centro del pixel)."""
        rx, ry, rw, rh = self.region
        fw, fh = self.frame
        return rx + (px + 0.5) * rw / fw, ry + (py + 0.5) * rh / fh

    def length(self, n: float) -> float:
        """Una longitud del cuadro (ancho, radio) en pixeles del escritorio."""
        rx, ry, rw, rh = self.region
        fw, fh = self.frame
        return n * ((rw / fw) + (rh / fh)) / 2


@dataclass(frozen=True)
class Shape:
    """Una figura lista para pintar, en coordenadas del escritorio."""

    verb: str
    points: tuple[Point, ...] = ()
    size: tuple[float, float] = (0.0, 0.0)
    radius: float = 0.0
    text: str = ""
    step: int = 0
    id: str | None = None
    color: str = DEFAULT_COLOR
    width: float = 3.0
    speed: float = SPEED_PRESETS["normal"]
    straight: bool = False
    keep: bool = False


@dataclass(frozen=True)
class Erase:
    """Borra un dibujo por id o los que caen dentro de un rectángulo."""

    id: str | None = None
    rect: tuple[float, float, float, float] | None = None


@dataclass(frozen=True)
class Clear:
    """Borra todos los dibujos."""


@dataclass
class _Options:
    id: str | None = None
    color: str = DEFAULT_COLOR
    width: float | None = None
    speed: float = SPEED_PRESETS["normal"]
    straight: bool = False
    keep: bool = False
    rest: list[str] = field(default_factory=list)


_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|\S+')


def tokens(text: str) -> list[str]:
    """Separa por espacios respetando el texto entre comillas."""
    return _TOKEN.findall(text)


def unquote(token: str) -> str:
    """Quita las comillas y resuelve los escapes que usa `commands.quote`."""
    body = token[1:-1]
    out: list[str] = []
    i = 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            out.append({"n": "\n", "t": "\t"}.get(nxt, nxt))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _color(value: str) -> str | None:
    if value in COLORS:
        return COLORS[value]
    if re.fullmatch(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})", value):
        return value
    return None


def _options(parts: list[str]) -> _Options:
    """Saca las opciones (@id, color=, width=, speed=, keep, straight) y deja
    los números y textos en `rest`."""
    o = _Options()
    for p in parts:
        key, _, value = p.partition("=")
        if p.startswith("@"):
            o.id = p[1:]
        elif key == "id" and value:
            o.id = value
        elif key == "color" and _color(value):
            o.color = _color(value) or o.color
        elif _color(p) and not p.startswith("#"):
            o.color = _color(p) or o.color
        elif key == "width":
            o.width = _num(value)
        elif key == "speed":
            o.speed = SPEED_PRESETS.get(value) or (_num(value) or o.speed)
        elif key == "icon":
            continue  # los íconos son símbolos de macOS: aquí no se pintan
        elif p == "keep":
            o.keep = True
        elif p == "straight":
            o.straight = True
        else:
            o.rest.append(p)
    return o


def _num(t: str) -> float | None:
    try:
        return float(t)
    except ValueError:
        return None


def _split(rest: list[str]) -> tuple[list[float], str, bool]:
    """Números, texto (el primero entre comillas) y si había un `#N`."""
    nums: list[float] = []
    text = ""
    element = False
    for t in rest:
        if t.startswith('"') and t.endswith('"') and len(t) >= 2:
            text = text or unquote(t)
        elif t.startswith("#") and t[1:].isdigit():
            element = True
        elif (n := _num(t)) is not None:
            nums.append(n)
    return nums, text, element


def parse(line: str, mapping: Mapping) -> Shape | Erase | Clear | None:
    """Una línea de dibujo a su figura en el escritorio; None si no se puede
    pintar aquí (un `#N` en pantalla completa o una línea incompleta)."""
    parts = tokens(line.strip())
    if not parts:
        return None
    verb = parts[0].lower()
    if verb == "clear":
        return Clear()
    o = _options(parts[1:])
    nums, text, element = _split(o.rest)
    if verb == "erase":
        if o.id:
            return Erase(id=o.id)
        if len(nums) >= 4:
            x, y = mapping.point(nums[0], nums[1])
            return Erase(rect=(x, y, mapping.length(nums[2]), mapping.length(nums[3])))
        return None
    if verb not in SHAPE_VERBS or element:
        return None
    step = 0
    if verb == "step" and nums:
        step = int(nums.pop(0))
    base = Shape(
        verb="box" if verb == "highlight" else verb,
        text=text,
        step=step,
        id=o.id,
        color=o.color,
        width=o.width if o.width is not None else (14.0 if verb == "marker" else 3.0),
        speed=o.speed,
        straight=o.straight,
        keep=o.keep or verb == "answer",
    )
    return _geometry(verb, nums, mapping, base)


def _geometry(verb: str, nums: list[float], m: Mapping, base: Shape) -> Shape | None:
    """Le pone a la figura base sus puntos y tamaños según el verbo."""
    if verb in ("box", "highlight", "ellipse") and len(nums) >= 4:
        return replace(base, points=(m.point(nums[0], nums[1]),), size=(m.length(nums[2]), m.length(nums[3])))
    if verb == "circle" and len(nums) >= 3:
        return replace(base, points=(m.point(nums[0], nums[1]),), radius=m.length(nums[2]))
    if verb in ("line", "arrow") and len(nums) >= 4:
        return replace(base, points=(m.point(nums[0], nums[1]), m.point(nums[2], nums[3])))
    if verb == "stroke" and len(nums) >= 4:
        return replace(base, points=tuple(m.point(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)))
    if verb in ("pen", "marker") and len(nums) >= 4:
        x, y = nums[0], nums[1]
        pts = [m.point(x, y)]
        for i in range(2, len(nums) - 1, 2):
            x, y = x + nums[i], y + nums[i + 1]
            pts.append(m.point(x, y))
        return replace(base, points=tuple(pts))
    if verb in ("step", "label", "card", "text", "point", "answer") and len(nums) >= 2:
        return replace(base, points=(m.point(nums[0], nums[1]),))
    if verb == "answer":
        return base  # sin lugar: la capa la pone junto a la barra
    return None
