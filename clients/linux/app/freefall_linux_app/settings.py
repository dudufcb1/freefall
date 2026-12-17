"""Preferencias de la app de Linux, en ~/.config/freefall/linux-app.json.

Si el archivo no existe se crea con los valores por defecto, para que se pueda
editar a mano. Un valor con el tipo equivocado se ignora y queda el de fábrica.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal, TypeVar

T = TypeVar("T")

CONFIG_DIR = Path.home() / ".config" / "freefall"
SETTINGS_PATH = CONFIG_DIR / "linux-app.json"
KEYS_PATH = CONFIG_DIR / "keys.env"

Confirm = Literal["ask", "smart", "approve"]
Corner = Literal["center", "left", "right"]
# "guia": explica, señala y dibuja, nunca da clics; "hacer": opera la computadora.
Mode = Literal["guia", "hacer"]


@dataclass
class Settings:
    # Atajo global que muestra la barra y la deja lista para escribir.
    hotkey: str = "<Ctrl><Alt>space"
    # Velocidad del puntero del agente en pixeles por segundo (0 brinca directo).
    mouse_speed: int = 2500
    # Micrófono abierto al arrancar (se apaga y prende con Ctrl+D o el botón).
    voice: bool = True
    # "smart": el tecleo pasa solo y lo riesgoso (enviar, borrar, pagar) se
    # confirma en la barra; "ask": todo lo que el cerebro marque se confirma;
    # "approve": nada pregunta.
    confirm: Confirm = "smart"
    stt_model: str = "stt-rt-v6"
    language_hints: list[str] = field(default_factory=lambda: ["es", "en"])
    # Reglas que el agente respeta siempre (van como memory.set al cerebro).
    custom_instructions: str = ""
    # Dónde se acomoda la barra arriba: al centro o en una esquina.
    corner: Corner = "center"
    # Palabras sueltas que, dichas solas, detienen la tarea en curso.
    stop_words: list[str] = field(default_factory=lambda: ["para", "detente", "alto", "stop", "ya para"])
    mode: Mode = "guia"
    # Monitor donde trabaja (el número del panel); 0 = donde esté el ratón.
    display: int = 0
    # Lo que se busca en esta sesión; va con cada instrucción para que no se desvíe.
    objective: str = ""
    # Mandar con cada instrucción la lista de ventanas abiertas (títulos incluidos).
    window_map: bool = True
    # Entrada de audio de donde escucha ("" = la del sistema; voz_limpia quita
    # lo que suena en las bocinas).
    mic: str = ""
    # Conversación enfocada: todo lo que se dice es para el agente y sobre el
    # tema; no se pasa por el filtro de "¿esto va para mí?".
    focused: bool = False


def load(path: Path = SETTINGS_PATH) -> Settings:
    """Lee las preferencias; crea el archivo con los valores de fábrica si falta."""
    defaults = Settings()
    if not path.exists():
        save(defaults, path)
        return defaults
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return defaults
    if not isinstance(raw, dict):
        return defaults
    d = defaults
    corners: dict[object, Corner] = {"center": "center", "left": "left", "right": "right"}
    confirms: dict[object, Confirm] = {"ask": "ask", "smart": "smart", "approve": "approve"}
    modes: dict[object, Mode] = {"guia": "guia", "hacer": "hacer"}
    return Settings(
        hotkey=_get(raw, "hotkey", d.hotkey),
        mouse_speed=_get(raw, "mouse_speed", d.mouse_speed),
        voice=_get(raw, "voice", d.voice),
        confirm=confirms.get(raw.get("confirm"), d.confirm),
        stt_model=_get(raw, "stt_model", d.stt_model),
        language_hints=_get(raw, "language_hints", d.language_hints),
        custom_instructions=_get(raw, "custom_instructions", d.custom_instructions),
        corner=corners.get(raw.get("corner"), d.corner),
        stop_words=_get(raw, "stop_words", d.stop_words),
        mode=modes.get(raw.get("mode"), d.mode),
        display=max(0, _get(raw, "display", d.display)),
        objective=_get(raw, "objective", d.objective),
        window_map=_get(raw, "window_map", d.window_map),
        mic=_get(raw, "mic", d.mic),
        focused=_get(raw, "focused", d.focused),
    )


def _get(raw: dict[str, object], name: str, default: T) -> T:
    """El valor del archivo si tiene el mismo tipo que el de fábrica; si no, el de fábrica."""
    value = raw.get(name)
    return value if type(value) is type(default) else default


def save(settings: Settings, path: Path = SETTINGS_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(settings), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_keys(path: Path = KEYS_PATH) -> dict[str, str]:
    """Las llaves de los modelos (`NOMBRE=valor` por línea) para el entorno del cerebro."""
    keys: dict[str, str] = {}
    if not path.exists():
        return keys
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        keys[name.strip()] = value.strip().strip("'\"")
    return keys
