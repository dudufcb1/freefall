"""Los comandos del agente contados en español para la actividad del panel:
"Señaló «Archivo»" en vez de `point 31 51 "Archivo"`."""

from __future__ import annotations

from .draw_lines import tokens, unquote

VERBS = {
    "answer": "Respondió",
    "point": "Señaló",
    "box": "Encerró",
    "highlight": "Encerró",
    "circle": "Marcó con un círculo",
    "ellipse": "Marcó con un óvalo",
    "arrow": "Dibujó una flecha",
    "line": "Trazó una línea",
    "stroke": "Dibujó a mano",
    "pen": "Dibujó a mano",
    "marker": "Resaltó",
    "label": "Puso una etiqueta",
    "card": "Dejó una nota",
    "text": "Escribió en pantalla",
    "erase": "Borró un dibujo",
    "clear": "Borró los dibujos",
    "click": "Clic",
    "double": "Doble clic",
    "move": "Movió el puntero",
    "drag": "Arrastró",
    "scroll": "Desplazó",
    "type": "Escribió",
    "press": "Presionó",
    "hold": "Mantuvo",
    "release": "Soltó",
    "open": "Abrió",
    "inspect": "Hizo zoom para ver mejor",
    "note": "Tomó nota",
    "focus": "Enfocó",
}
QUIET = {"wait"}


def describe(line: str) -> str | None:
    """El renglón para la actividad, o None si no vale la pena mostrarlo."""
    parts = tokens(line.strip())
    if not parts:
        return None
    verb = parts[0].lower()
    if verb in QUIET:
        return None
    quoted = [unquote(p) for p in parts[1:] if p.startswith('"') and p.endswith('"') and len(p) >= 2]
    text = quoted[0] if quoted else ""
    if verb == "step" and len(parts) > 1:
        return f"Paso {parts[1]}" + (f": «{text}»" if text else "")
    action = VERBS.get(verb)
    if action is None:
        return line
    if verb == "answer":
        return f"{action}: {text}" if text else action
    if verb == "press":
        return f"{action} {' '.join(parts[1:2])}"
    if text:
        return f"{action}: «{text[:120]}»"
    return action
