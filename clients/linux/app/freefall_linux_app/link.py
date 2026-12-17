"""Los dos procesos detrás de la app: el cerebro (Python, en 127.0.0.1:8765) y
el cliente de Rust en modo app, que ve la pantalla y da los clics.

Con el cliente se habla por su entrada y su salida estándar, un JSON por línea
(ver `clients/core/src/app.rs`). Las líneas que llegan se entregan en el hilo
de GTK, así que los callbacks pueden tocar la interfaz directo.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib  # noqa: E402

from .settings import Settings, load_keys  # noqa: E402

REPO = Path(__file__).resolve().parents[4]
BRAIN_BIN = REPO / ".venv" / "bin" / "freefall"
CLIENT_BIN = REPO / "clients" / "target" / "release" / "freefall-linux"
BRAIN_PORT = 8765
STATE_DIR = Path.home() / ".local" / "state" / "freefall"

UiEvent = dict[str, object]
RESPAWN_DELAY_MS = 1500
MAX_RESPAWNS_PER_MINUTE = 3
# Modo de la app (preferencias) -> modo del cliente y del cerebro.
CLIENT_MODES = {"guia": "guide", "hacer": "drive"}


def brain_listening(port: int = BRAIN_PORT) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


class Brain:
    """Arranca el cerebro si no hay uno escuchando y lo apaga al salir."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen[bytes] | None = None

    def ensure(self, timeout_s: float = 20.0) -> None:
        if brain_listening():
            return
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        log = open(STATE_DIR / "brain.log", "ab")  # queda abierto: el proceso hijo escribe ahí mientras vive
        env = dict(os.environ, **load_keys())
        self.proc = subprocess.Popen(
            [str(BRAIN_BIN), "serve", "--host", "127.0.0.1", "--runs-dir", str(STATE_DIR / "runs")],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=str(Path.home()),
        )
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if brain_listening():
                return
            if self.proc.poll() is not None:
                break
            time.sleep(0.1)
        raise RuntimeError(f"el cerebro no arrancó; revisa {STATE_DIR / 'brain.log'}")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class ClientLink:
    """El cliente de Rust en modo app: manda órdenes y entrega sus eventos."""

    def __init__(self, settings: Settings, on_event: Callable[[UiEvent], None]) -> None:
        self.on_event = on_event
        # Las mismas preferencias que la app va cambiando (modo): si el cliente
        # se cae, se vuelve a levantar con las de ese momento.
        self.settings = settings
        self.quitting = False
        self._deaths: list[float] = []
        self._buffer = b""
        self.proc = self._spawn()

    def _spawn(self) -> subprocess.Popen[bytes]:
        """Arranca el cliente con las preferencias actuales y escucha su salida."""
        settings = self.settings
        # En "smart" el cliente pregunta y la app decide qué se aprueba sola.
        policy = "approve" if settings.confirm == "approve" else "ask"
        args = [str(CLIENT_BIN), "app", "--confirm", policy, "--mode", CLIENT_MODES[settings.mode]]
        if settings.custom_instructions.strip():
            args += ["--memory", settings.custom_instructions.strip()]
        env = dict(os.environ, FREEFALL_MOUSE_SPEED=str(settings.mouse_speed))
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=open(STATE_DIR / "client.log", "ab"),  # queda abierto: el proceso hijo escribe ahí mientras vive
            env=env,
        )
        stdout = proc.stdout
        assert stdout is not None
        self._buffer = b""
        GLib.io_add_watch(stdout.fileno(), GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN | GLib.IOCondition.HUP, self._read)
        return proc

    def _died(self) -> None:
        """El cliente se cerró solo: se vuelve a levantar, salvo que truene en
        cadena (más de 3 veces en un minuto), y ahí se avisa."""
        if self.quitting:
            return
        now = time.monotonic()
        self._deaths = [t for t in self._deaths if now - t < 60] + [now]
        if len(self._deaths) > MAX_RESPAWNS_PER_MINUTE:
            self.on_event({"type": "error", "code": "client", "message": "el cliente se cerró varias veces seguidas; revisa client.log"})
            return
        self.on_event({"type": "error", "code": "client-restart", "message": "el cliente se cerró; lo vuelvo a levantar"})

        def respawn() -> bool:
            if not self.quitting:
                self.proc = self._spawn()
            return False

        GLib.timeout_add(RESPAWN_DELAY_MS, respawn)

    def _read(self, fd: int, condition: GLib.IOCondition) -> bool:
        """Junta lo que llegó, entrega cada línea completa y sigue escuchando."""
        if condition & GLib.IOCondition.HUP and not condition & GLib.IOCondition.IN:
            self._died()
            return False
        chunk = os.read(fd, 65536)
        if not chunk:
            self._died()
            return False
        self._buffer += chunk
        *lines, self._buffer = self._buffer.split(b"\n")
        for raw in lines:
            if not raw.strip():
                continue
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                self.on_event(event)
        return True

    def send(self, command: dict[str, object]) -> None:
        stdin: IO[bytes] | None = self.proc.stdin
        if stdin is None or self.proc.poll() is not None:
            return
        try:
            stdin.write((json.dumps(command, ensure_ascii=False) + "\n").encode())
            stdin.flush()
        except BrokenPipeError:
            pass

    def restart(self, mode: str | None = None) -> None:
        """Conversación nueva con el cerebro (limpia el contexto), en otro modo si se da."""
        self.send({"type": "restart", "mode": CLIENT_MODES[mode] if mode else None})

    def display(self, display: int) -> None:
        """Fija el monitor de trabajo; 0 = el que tenga el ratón."""
        self.send({"type": "display", "display": display or None})

    def steer(self, text: str) -> None:
        """Corrige la tarea en curso: el cliente la interrumpe y manda el texto."""
        self.send({"type": "steer", "text": text})

    def text(self, text: str) -> None:
        self.send({"type": "text", "text": text})

    def stop(self) -> None:
        self.send({"type": "stop"})

    def confirm(self, confirm_id: str, approved: bool) -> None:
        self.send({"type": "confirm", "id": confirm_id, "approved": approved})

    def quit(self) -> None:
        self.quitting = True
        self.send({"type": "quit"})
        try:
            self.proc.wait(3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
