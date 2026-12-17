"""Prompts editables por el usuario: si existe un archivo Markdown con el nombre
de una pieza del prompt en ~/.config/freefall/prompts/ (o en la carpeta de
FREEFALL_PROMPTS_DIR), se usa ese texto en lugar del que trae el código; si no
existe o está vacío, se usa el del código.

Los archivos se leen en cada turno, así que un cambio aplica en la siguiente
instrucción sin reiniciar nada. Un comentario HTML al inicio del archivo
(<!-- ... -->) se ignora: sirve para anotar qué huecos lleva la plantilla.

    python -c "from freefall.brain.prompt_files import export; export()"

escribe las piezas que traiga el código en esa carpeta, sin pisar las que ya
existan, para usarlas de punto de partida.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

# Pieza del prompt -> archivo. Los huecos entre llaves se llenan al armar el
# prompt; si un archivo los rompe, se usa la pieza del código para ese turno.
PIECES: dict[str, str] = {
    "operar": "Prompt principal: el agente opera la computadora. Huecos: {os_name}, {modifier}, "
    "{shortcuts}, {draw} (la pieza dibujar-en-pantalla) y {draw_in_app} (la pieza dibujar-en-apps).",
    "guia": "Modo Guía con dibujos: explica, señala y dibuja; nunca da clics.",
    "guia-sin-dibujos": "Modo Guía para clientes que no dibujan figuras: solo say, point y tinta básica.",
    "dibujar-en-pantalla": "Sección de cómo marcar la pantalla del usuario mientras actúa (va en {draw}).",
    "dibujar-en-apps": "Cómo dibujar con el ratón dentro de una app (va en {draw_in_app}).",
    "idioma": "Línea del idioma del usuario. Hueco: {name} (por ejemplo Spanish).",
}

_LEADING_COMMENT = re.compile(r"\A\s*<!--.*?-->\s*", re.DOTALL)


def prompts_dir() -> Path:
    custom = os.environ.get("FREEFALL_PROMPTS_DIR")
    return Path(custom).expanduser() if custom else Path.home() / ".config" / "freefall" / "prompts"


def load(name: str, default: str) -> str:
    """El texto de `name`.md si existe y trae algo; si no, `default`. Respeta
    el salto de línea inicial y final que tenga la pieza del código, porque
    algunas se pegan a otras."""
    path = prompts_dir() / f"{name}.md"
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return default
    text = _LEADING_COMMENT.sub("", raw, count=1).strip()
    if not text:
        return default
    lead = "\n" if default.startswith("\n") else ""
    tail = "\n" if default.endswith("\n") else ""
    return lead + text + tail


def fill(piece: str, default: str, /, **values: str) -> str:
    """Carga la pieza y llena sus huecos. Si el archivo del usuario trae llaves
    que no cuadran, se usa la pieza del código para no dejar al agente sin prompt.
    Los dos primeros van por posición porque `name` es un hueco (idioma.md)."""
    text = load(piece, default)
    try:
        return text.format(**values)
    except (KeyError, IndexError, ValueError):
        return default.format(**values)


def defaults() -> dict[str, str]:
    """Las piezas tal como las trae el código (plantillas, con sus huecos)."""
    from . import prompt

    return {
        "operar": prompt._TEMPLATE,
        "guia": prompt.GUIDE_PROMPT,
        "guia-sin-dibujos": prompt.GUIDE_PROMPT_V1,
        "dibujar-en-pantalla": prompt.DRAW_SECTION,
        "dibujar-en-apps": prompt.DRAW_IN_APP,
        "idioma": prompt.LANGUAGE_PROMPT,
    }


def export(target: Path | None = None, overwrite: bool = False) -> list[Path]:
    """Escribe cada pieza en `target` (por defecto la carpeta de prompts) con
    un comentario al inicio que dice qué es. No pisa archivos que ya existan
    salvo con `overwrite`. Devuelve los archivos escritos."""
    folder = target or prompts_dir()
    folder.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name, text in defaults().items():
        path = folder / f"{name}.md"
        if path.exists() and not overwrite:
            continue
        path.write_text(f"<!-- {PIECES[name]} -->\n\n{text.strip()}\n", encoding="utf-8")
        written.append(path)
    return written
