"""Micrófono siempre abierto con transcripción en vivo de Soniox.

El audio sale de `parec` (PCM 16 bits, 16 kHz, mono). Un detector de voz local
por energía decide cuándo hay alguien hablando: solo entonces se abre la sesión
con Soniox y se manda el audio, con unos milisegundos de antes para no comerse
la primera sílaba. Así el silencio no gasta crédito. Soniox marca el fin de la
frase (`<end>`) y ahí se entrega el texto final; mientras tanto, el parcial.

Todo corre en un hilo propio con su loop de asyncio; los callbacks se llaman
en el hilo de GTK con `GLib.idle_add`.
"""

from __future__ import annotations

import asyncio
import json
import math
import struct
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib  # noqa: E402
from websockets.asyncio.client import ClientConnection, connect  # noqa: E402
from websockets.exceptions import ConnectionClosed, WebSocketException  # noqa: E402

SONIOX_URL = "wss://stt-rt.soniox.com/transcribe-websocket"
RATE = 16000
CHUNK_MS = 20
CHUNK_BYTES = RATE * 2 * CHUNK_MS // 1000
PREROLL_CHUNKS = 15  # 300 ms antes de que el detector se dé cuenta
# Tras la última voz, cuánto se sigue mandando antes de cerrar la sesión.
HANGOVER_S = 2.5
# RMS mínimo (de 0 a 32767) para contar como voz; se ajusta al ruido del cuarto.
# Un micrófono lejano (el de la cámara) deja la voz normal entre 300 y 800.
MIN_SPEECH_RMS = 250.0
# Registro de niveles, uno por segundo, para saber qué está oyendo.
LEVEL_LOG = Path.home() / ".local" / "state" / "freefall" / "voice.log"


@dataclass
class VoiceCallbacks:
    partial: Callable[[str], None]
    # La frase cerrada y la probabilidad de que fuera para el agente (None: no se supo).
    final: Callable[[str, float | None], None]
    state: Callable[[str], None]  # "listening", "hearing", "muted", "error: ..."


def rms(chunk: bytes) -> float:
    """Raíz del promedio de cuadrados de las muestras de 16 bits."""
    n = len(chunk) // 2
    if n == 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", chunk[: n * 2])
    return math.sqrt(sum(s * s for s in samples) / n)


class SpeechGate:
    """Detector de voz por energía con umbral que sigue al ruido de fondo."""

    def __init__(self) -> None:
        self.noise = 120.0

    def threshold(self) -> float:
        return max(MIN_SPEECH_RMS, self.noise * 2.5)

    def is_speech(self, level: float) -> bool:
        threshold = self.threshold()
        speech = level > threshold
        if not speech:
            # El ruido de fondo se adapta despacio y solo con lo que no es voz.
            self.noise = 0.98 * self.noise + 0.02 * level
        return speech


class LevelLog:
    """Escribe cada segundo el nivel más alto que oyó el micrófono, el umbral
    y si había sesión con Soniox. Se reinicia cada vez que arranca la app."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.file = path.open("w", encoding="utf-8")
        self.since = 0.0
        self.peak = 0.0
        self.voiced = 0

    def add(self, now: float, level: float, gate: SpeechGate, speech: bool, muted: bool, streaming: bool) -> None:
        self.peak = max(self.peak, level)
        self.voiced += int(speech)
        if now - self.since < 1.0:
            return
        state = "silenciado" if muted else ("mandando a Soniox" if streaming else "esperando voz")
        self.file.write(
            f"{time.strftime('%H:%M:%S')} pico={self.peak:.0f} umbral={gate.threshold():.0f} "
            f"ruido={gate.noise:.0f} cuadros_con_voz={self.voiced} {state}\n"
        )
        self.file.flush()
        self.since, self.peak, self.voiced = now, 0.0, 0

    def close(self) -> None:
        self.file.close()


class Transcript:
    """Junta los tokens de Soniox: los finales se acumulan; el parcial se
    reemplaza en cada mensaje. `<end>` cierra la frase."""

    def __init__(self) -> None:
        self.final = ""
        self.pending = ""

    def apply(self, tokens: list[dict[str, object]]) -> list[str]:
        """Aplica un mensaje; devuelve las frases que se cerraron."""
        done: list[str] = []
        self.pending = ""
        for t in tokens:
            text = t.get("text")
            if not isinstance(text, str):
                continue
            if text == "<end>":
                phrase = self.final.strip()
                if phrase:
                    done.append(phrase)
                self.final = ""
                continue
            if t.get("is_final") is True:
                self.final += text
            else:
                self.pending += text
        return done

    def text(self) -> str:
        return (self.final + self.pending).strip()

    def flush(self) -> str:
        phrase = (self.final + self.pending).strip()
        self.final = self.pending = ""
        return phrase


class Voice:
    """El micrófono y la sesión de Soniox; `muted` lo apaga sin cerrar nada."""

    def __init__(self, api_key: str, model: str, hints: list[str], cb: VoiceCallbacks, device: str = "") -> None:
        self.api_key = api_key
        # Entrada de PulseAudio/PipeWire de donde se graba; "" es la del sistema.
        self.device = device
        self.model = model
        self.hints = hints
        self.cb = cb
        self.muted = False
        # Objetivo y tarea en curso para juzgar si una frase va para el agente;
        # la app lo reemplaza (se lee desde el hilo de voz, solo lectura).
        self.context: Callable[[], str] = lambda: ""
        # False en conversación enfocada: ninguna frase se descarta.
        self.judging: Callable[[], bool] = lambda: True
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="freefall-voice", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def set_muted(self, muted: bool) -> None:
        self.muted = muted
        self._emit(self.cb.state, "muted" if muted else "listening")

    def _final(self, phrase: str) -> None:
        """Pregunta si la frase iba para el agente y la entrega con esa probabilidad."""

        async def judge() -> None:
            # En conversación enfocada todo va para el agente: no se pregunta.
            judge = self._judge if self.judging() else None
            p = await judge.addressed(phrase, self.context()) if judge else None

            def deliver() -> bool:
                self.cb.final(phrase, p)
                return False

            GLib.idle_add(deliver)

        asyncio.get_running_loop().create_task(judge())

    def _emit(self, fn: Callable[[str], None], value: str) -> None:
        def deliver() -> bool:
            fn(value)
            return False  # una sola vez

        GLib.idle_add(deliver)

    def _run(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception as exc:  # el hilo no debe morir en silencio
            self._emit(self.cb.state, f"error: {exc}")

    async def _main(self) -> None:
        try:
            from .judge import Judge

            self._judge: Judge | None = Judge()
        except Exception:  # sin decisor, todas las frases pasan
            self._judge = None
        mic = await asyncio.create_subprocess_exec(
            "parec",
            *([f"--device={self.device}"] if self.device else []),
            "--raw",
            "--format=s16le",
            f"--rate={RATE}",
            "--channels=1",
            f"--latency-msec={CHUNK_MS}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert mic.stdout is not None
        gate = SpeechGate()
        preroll: deque[bytes] = deque(maxlen=PREROLL_CHUNKS)
        audio: asyncio.Queue[bytes | None] | None = None
        session: asyncio.Task[None] | None = None
        last_voice = 0.0
        loop = asyncio.get_running_loop()
        levels = LevelLog(LEVEL_LOG)
        self._emit(self.cb.state, "muted" if self.muted else "listening")
        try:
            while not self._stop.is_set():
                chunk = await mic.stdout.readexactly(CHUNK_BYTES)
                now = loop.time()
                level = rms(chunk)
                speech = not self.muted and gate.is_speech(level)
                levels.add(now, level, gate, speech, self.muted, session is not None and not session.done())
                if speech:
                    last_voice = now
                if session is None or session.done():
                    audio = None
                    if speech:
                        audio = asyncio.Queue()
                        for old in preroll:
                            audio.put_nowait(old)
                        session = asyncio.create_task(self._session(audio))
                        self._emit(self.cb.state, "hearing")
                    preroll.append(chunk)
                    continue
                assert audio is not None
                audio.put_nowait(chunk)
                if now - last_voice > HANGOVER_S or self.muted:
                    audio.put_nowait(None)  # fin del audio: Soniox entrega lo que falte y cierra
                    await session
                    session = None
                    self._emit(self.cb.state, "muted" if self.muted else "listening")
        finally:
            levels.close()
            mic.kill()
            await mic.wait()

    async def _session(self, audio: asyncio.Queue[bytes | None]) -> None:
        """Una sesión con Soniox mientras dura la voz."""
        config = {
            "api_key": self.api_key,
            "model": self.model,
            "audio_format": "pcm_s16le",
            "sample_rate": RATE,
            "num_channels": 1,
            "language_hints": self.hints,
            "enable_endpoint_detection": True,
        }
        transcript = Transcript()
        try:
            async with connect(SONIOX_URL) as ws:
                await ws.send(json.dumps(config))
                sender = asyncio.create_task(self._send(ws, audio))
                try:
                    await self._receive(ws, transcript)
                finally:
                    sender.cancel()
        except (OSError, ConnectionClosed, WebSocketException) as exc:
            self._emit(self.cb.state, f"error: Soniox: {exc}")
        leftover = transcript.flush()
        if leftover:
            self._final(leftover)

    async def _send(self, ws: ClientConnection, audio: asyncio.Queue[bytes | None]) -> None:
        while True:
            chunk = await audio.get()
            if chunk is None:
                await ws.send("")  # cadena vacía = fin del audio
                return
            await ws.send(chunk)

    async def _receive(self, ws: ClientConnection, transcript: Transcript) -> None:
        async for message in ws:
            payload = json.loads(message)
            if not isinstance(payload, dict):
                continue
            if payload.get("error_code") is not None:
                self._emit(self.cb.state, f"error: Soniox: {payload.get('error_message')}")
                return
            tokens = payload.get("tokens", [])
            if isinstance(tokens, list):
                for phrase in transcript.apply([t for t in tokens if isinstance(t, dict)]):
                    self._final(phrase)
                partial = transcript.text()
                if partial:
                    self._emit(self.cb.partial, partial)
            if payload.get("finished"):
                return


# Nombre legible de las entradas conocidas; la primera es la recomendada.
KNOWN_SOURCES = {"voz_limpia": "Voz limpia: quita lo que suena en tus bocinas (recomendado)"}


def list_sources() -> list[tuple[str, str]]:
    """Las entradas de audio (sin los monitores de las bocinas) como
    (nombre, etiqueta); la primera es "la del sistema" ("")."""
    try:
        out = subprocess.run(["pactl", "-f", "json", "list", "sources"], capture_output=True, text=True, timeout=3)
        sources = json.loads(out.stdout or "[]")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        sources = []
    try:
        default = subprocess.run(["pactl", "get-default-source"], capture_output=True, text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        default = ""
    names = {
        s.get("name"): s.get("description")
        for s in (sources if isinstance(sources, list) else [])
        if isinstance(s, dict)
    }
    default_label = names.get(default)
    system = f"La del sistema ({default_label})" if isinstance(default_label, str) else "La del sistema"
    items: list[tuple[str, str]] = [("", system)]
    for s in sources if isinstance(sources, list) else []:
        name = s.get("name") if isinstance(s, dict) else None
        if not isinstance(name, str) or name.endswith(".monitor"):
            continue
        description = s.get("description")
        label = KNOWN_SOURCES.get(name) or (description if isinstance(description, str) and description != "(null)" else name)
        items.append((name, label))
    items.sort(key=lambda item: (item[0] not in KNOWN_SOURCES, item[0] != ""))
    return items
