"""La app de escritorio de Freefall para Linux (X11): une el cerebro, el
cliente que actúa, la voz, la barra y la capa de dibujos.

Flujo: hablas (o escribes con Ctrl+Espacio) -> la frase llega al cliente ->
el cerebro planea -> el cliente da clics y teclea, avisando dónde actúa y qué
dibuja -> la barra muestra el estado y la respuesta. Esc dos veces, el botón
de parar, decir "para" o el mismo atajo con la barra abierta detienen la tarea.
"""

from __future__ import annotations

import os
import signal
import sys
import unicodedata

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Keybinder", "3.0")
from gi.repository import Gdk, GLib, Gtk, Keybinder  # noqa: E402

from . import draw_lines  # noqa: E402
from .activity import describe  # noqa: E402
from .bar import Bar  # noqa: E402
from .desktop import Display, context_block, open_windows  # noqa: E402
from .panel import Panel  # noqa: E402
from .link import STATE_DIR, Brain, ClientLink, UiEvent  # noqa: E402
from .overlay import Overlay  # noqa: E402
from .settings import Settings, load, load_keys, save  # noqa: E402
from .steering import Steering  # noqa: E402
from .voice import Voice, VoiceCallbacks, list_sources  # noqa: E402

LABELS = {
    "Listening": ("listening", "Te escucho. Dime qué hacer…"),
    "Working": ("working", "Trabajando…"),
    "Thinking": ("working", "Pensando…"),
    "Paused": ("listening", "En pausa. Dime qué sigue…"),
}
# Lo que agrega el cerebro cuando confirma solo por no conocer el foco del teclado.
UNKNOWN_FOCUS = "the focused element is unknown"


def only_typing(summary: str) -> bool:
    """La confirmación es por teclear texto (con saltos de línea o sin saber
    qué tiene el foco), no por un clic o una tecla que el decisor vio riesgosa."""
    return summary.startswith("type ") or UNKNOWN_FOCUS in summary
YES = {"si", "sí", "dale", "hazlo", "adelante", "ok", "va", "confirmo"}
NO = {"no", "cancela", "mejor no", "detente"}


FRIENDLY_ERRORS = (
    ("HTTP 503", "El modelo está saturado en este momento. Vuelve a intentarlo o cambia de modelo."),
    ("HTTP 429", "Se llegó al límite de uso del modelo. Espera un momento o cambia de modelo."),
    ("HTTP 401", "La llave del modelo no es válida. Revisa ~/.config/freefall/keys.env."),
    ("HTTP 403", "La llave del modelo no tiene permiso para ese modelo."),
    ("timed out", "El modelo tardó demasiado en contestar. Vuelve a intentarlo."),
)


def friendly_error(message: str) -> str:
    """Los errores comunes del modelo en español; los demás tal cual, recortados."""
    for needle, text in FRIENDLY_ERRORS:
        if needle in message:
            return text
    return message if len(message) <= 240 else message[:237] + "…"


PID_FILE = STATE_DIR / "app.pid"
# Debajo de esta probabilidad, la frase se toma como plática con alguien más.
ADDRESSED_MIN = 0.5
HOTKEY_FALLBACKS = ("<Ctrl><Alt>space", "<Super>space", "<Ctrl><Shift>space")


def hotkey_label(hotkey: str) -> str:
    """`<Ctrl><Alt>space` como lo lee una persona: Ctrl+Alt+Espacio."""
    parts = hotkey.replace(">", "> ").replace("<", "").replace(">", "").split()
    names = {"space": "Espacio", "super": "Super", "ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "primary": "Ctrl"}
    return "+".join(names.get(p.lower(), p) for p in parts)


def norm(text: str) -> str:
    """Minúsculas, sin acentos ni puntuación: para comparar lo que se dijo."""
    t = unicodedata.normalize("NFD", text.lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return " ".join("".join(c if c.isalnum() or c.isspace() else " " for c in t).split())


class App:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.confirm_id: str | None = None
        self.steering = Steering()
        self.displays: list[Display] = []
        self.brain = Brain()
        self.brain.ensure()
        self.panel = Panel(
            self.set_mode,
            self.set_display,
            self.set_objective,
            self.clear_context,
            self.quit,
            self.set_mic_source,
            self.set_focused,
        )
        self.panel.set_values(settings.mode, settings.display, settings.objective)
        self.panel.set_mics(list_sources(), settings.mic, settings.focused)
        self.bar = Bar(self.submit, self.stop, self.set_mic, self.reply_confirm, settings.corner, self.panel)
        self.overlay = Overlay()
        self.link = ClientLink(settings, self.on_event)
        self.voice = self._start_voice()
        self.bar.connect("destroy", lambda _w: self.quit())
        self.bar.connect("configure-event", self._on_bar_configure)
        self._mask_bar()
        self.bar.place()
        self.bar.show_all()
        if self.overlay.get_screen().is_composited():
            self.overlay.show_all()
        else:
            # Sin compositor una ventana transparente sale negra y taparía todo.
            self.bar.show_reply("Este escritorio no tiene compositor: los dibujos no se van a ver.", "error")
        GLib.timeout_add(300, self._anchor_answers)
        self._bind_hotkey()

    def _bind_hotkey(self) -> None:
        """Registra el atajo de las preferencias; si otra app ya lo tiene
        (Ulauncher usa Ctrl+Espacio), prueba los de respaldo y avisa cuál quedó."""
        for hotkey in [self.settings.hotkey, *HOTKEY_FALLBACKS]:
            if Keybinder.bind(hotkey, lambda _k: self.bar.toggle_typing()):
                name = hotkey_label(hotkey)
                self.bar.entry.set_placeholder_text(f"Dile qué hacer…   {name} para escribir")
                if hotkey != self.settings.hotkey:
                    self.bar.show_reply(f"{hotkey_label(self.settings.hotkey)} lo usa otra app; quedó {name}.")
                return
        self.bar.show_reply("No pude registrar ningún atajo: otra app los tiene.", "error")

    def _start_voice(self) -> Voice | None:
        key = load_keys().get("SONIOX_API_KEY", "")
        if not key:
            self.bar.set_mic(False)
            self.bar.show_reply("Sin llave de Soniox en ~/.config/freefall/keys.env: solo texto.", "error")
            return None
        voice = Voice(
            key,
            self.settings.stt_model,
            self.settings.language_hints,
            VoiceCallbacks(partial=self.on_partial, final=self.on_final, state=self.on_voice_state),
            device=self.settings.mic,
        )
        voice.muted = not self.settings.voice
        voice.context = self._judge_context
        voice.judging = lambda: not self.settings.focused
        self.bar.set_mic(self.settings.voice)
        voice.start()
        return voice

    def _on_bar_configure(self, _w: Gtk.Widget, _e: Gdk.EventConfigure) -> bool:
        """La barra se movió o cambió de tamaño. Devuelve False a propósito: si
        este manejador devolviera algo verdadero, GTK dejaría de acomodar y
        repintar la ventana (así se congeló el panel)."""
        self._mask_bar()
        self._anchor_answers()
        return False

    def _judge_context(self) -> str:
        """Lo que el filtro de "¿esto va para mí?" necesita saber: el objetivo,
        la tarea que está haciendo (o que se acaba de cortar) y el modo."""
        lines: list[str] = []
        mode = "explicar y señalar" if self.settings.mode == "guia" else "operar la computadora"
        lines.append(f"Modo: {mode}.")
        if self.settings.objective.strip():
            lines.append(f"Objetivo de la sesión: {self.settings.objective.strip()}")
        current = self.steering.current()
        if current:
            lines.append(f"Tarea en curso o recién cortada: {current}")
        return "\n".join(lines)

    def _mask_bar(self) -> bool:
        """Le dice al cliente dónde está la barra para taparla en los cuadros:
        si el modelo la viera cambiar ("Pensando…", "Trabajando…") creería que
        la pantalla cambió y replanearía sin parar."""
        x, y = self.bar.get_position()
        w, h = self.bar.get_size()
        self.link.send({"type": "mask", "rects": [[x, y, w, h]]})
        return False

    def _anchor_answers(self) -> bool:
        self.overlay.answer_anchor_y = self.bar.answer_anchor()
        self.overlay.answer_center_x = self.bar.answer_center_x()
        return False

    # ------------------------------------------------------------ lo que hace el usuario

    def submit(self, text: str) -> None:
        self.overlay.clear()
        self.bar.show_reply(f"Tú: {text}")
        self.bar.set_status("working", "Pensando…")
        self.panel.log("you", f"Tú: {text}")
        # Con una tarea a medias el cerebro no acepta texto nuevo: se interrumpe
        # primero (steer) y va la orden original con la aclaración.
        busy = self.steering.active
        message = self._instruction(self.steering.compose(text))
        if busy:
            self.link.steer(message)
        else:
            self.link.text(message)

    def _instruction(self, request: str) -> str:
        """Lo que recibe el cerebro: el objetivo de la sesión, el mapa del
        escritorio para que se ubique y, al final, lo que se pide ahora."""
        parts: list[str] = []
        objective = self.settings.objective.strip()
        if objective:
            parts.append(f"[Objetivo de esta sesión; mantente enfocado en esto]\n{objective}")
        if self.settings.window_map and self.displays:
            working = self._working_display()
            windows = open_windows(self.displays)
            parts.append(context_block(working, self.displays, windows, acting=self.settings.mode == "hacer"))
        if not parts:
            return request
        return "\n\n".join([*parts, f"[Lo que te pido ahora]\n{request}"])

    def _working_display(self) -> Display | None:
        """El monitor fijo del panel o, si no hay, el que tiene el ratón."""
        if self.settings.display:
            return next((d for d in self.displays if d.id == self.settings.display), None)
        pointer = Gdk.Display.get_default().get_default_seat().get_pointer()
        _, px, py = pointer.get_position()
        return next((d for d in self.displays if d.contains(px, py)), None)

    def stop(self) -> None:
        self.steering.reset()
        self.link.stop()
        self.panel.log("info", "Lo detuviste.")

    # ------------------------------------------------------------ panel

    def set_mode(self, mode: str) -> None:
        self.settings.mode = "guia" if mode == "guia" else "hacer"
        save(self.settings)
        self._fresh_start()
        self.link.restart(self.settings.mode)
        label = "Guía: explica y señala, no da clics" if self.settings.mode == "guia" else "Hacer: opera la compu"
        self.panel.log("info", f"Modo {label}. Conversación nueva.")

    def set_display(self, display: int) -> None:
        self.settings.display = display
        save(self.settings)
        self.link.display(display)
        where = "donde esté el ratón" if not display else f"monitor {display}"
        self.panel.log("info", f"Trabaja en: {where}.")

    def set_objective(self, objective: str) -> None:
        self.settings.objective = objective
        save(self.settings)
        self.panel.log("info", f"Objetivo: {objective}" if objective else "Sin objetivo.")

    def set_mic_source(self, source: str) -> None:
        """Cambia la entrada de audio: se reinicia la escucha con la nueva."""
        self.settings.mic = source
        save(self.settings)
        if self.voice:
            self.voice.stop()
        self.voice = self._start_voice()
        self.panel.log("info", f"Micrófono: {source or 'el del sistema'}.")

    def set_focused(self, focused: bool) -> None:
        self.settings.focused = focused
        save(self.settings)
        self.panel.log(
            "info",
            "Conversación enfocada: todo lo que digas es para él." if focused else "Vuelve a descartar la plática ajena.",
        )

    def clear_context(self) -> None:
        self._fresh_start()
        self.link.restart()
        self.panel.log("info", "Contexto limpio: conversación nueva.")

    def _fresh_start(self) -> None:
        self.steering.reset()
        self.overlay.clear()
        self.bar.confirm_row.hide()
        self.bar.show_reply("")

    def set_mic(self, on: bool) -> None:
        if self.voice:
            self.voice.set_muted(not on)

    def reply_confirm(self, approved: bool) -> None:
        if self.confirm_id:
            self.link.confirm(self.confirm_id, approved)
            self.confirm_id = None
            self.bar.set_status("working")
            self.bar.show_reply("Va." if approved else "No lo hago.")

    # ------------------------------------------------------------ voz

    def on_partial(self, text: str) -> None:
        self.bar.show_reply(text, "hearing")

    def on_final(self, text: str, addressed: float | None) -> None:
        said = norm(text)
        if self.bar.confirming():
            if said in YES:
                self.bar.confirm_row.hide()
                self.reply_confirm(True)
                return
            if said in NO:
                self.bar.confirm_row.hide()
                self.reply_confirm(False)
                return
        if said in {norm(w) for w in self.settings.stop_words}:
            self.stop()
            self.bar.show_reply("Detenido.")
            return
        if not self.settings.focused and addressed is not None and addressed < ADDRESSED_MIN:
            self.bar.show_reply(f"(no era para mí) {text}", "hearing")
            self.panel.log("info", f"No era para mí: {text}")
            return
        self.submit(text)

    def on_voice_state(self, state: str) -> None:
        if state.startswith("error"):
            self.bar.show_reply(state.removeprefix("error: "), "error")
        elif state == "hearing" and self.bar.status in ("listening", "muted"):
            self.bar.set_status("hearing")
        elif state in ("listening", "muted") and self.bar.status in ("listening", "hearing", "muted"):
            self.bar.set_status(state)

    # ------------------------------------------------------------ lo que avisa el cliente

    def on_event(self, e: UiEvent) -> None:
        kind = e.get("type")
        if kind == "ready":
            muted = self.voice is None or self.voice.muted
            self.bar.set_status("muted" if muted else "listening", "Te escucho. Dime qué hacer…")
            self._ready(e)
        elif kind == "step":
            self._step(e)
        elif kind == "label":
            status, hint = LABELS.get(str(e.get("label")), ("working", None))
            if self.voice and self.voice.muted and status == "listening":
                status = "muted"
            self.bar.set_status(status, hint)
        elif kind in ("say", "done"):
            self.bar.show_reply(str(e.get("text", "")))
            self.panel.log("said" if kind == "say" else "done", str(e.get("text", "")))
        elif kind == "task":
            self.steering.task(str(e.get("state", "")))
            if e.get("state") in ("done", "stopped"):
                self.panel.log("info", "Terminó." if e.get("state") == "done" else "Se detuvo la tarea.")
            if e.get("state") == "done" and self.bar.status == "working":
                self.bar.set_status("listening")
        elif kind == "confirm":
            self.confirm_id = str(e.get("id"))
            summary = str(e.get("summary", ""))
            if self.settings.confirm == "smart" and only_typing(summary):
                # Solo pregunta porque no sabe qué tiene el foco al teclear:
                # se aprueba sola para no frenar cada texto que escribe.
                self.link.confirm(self.confirm_id, True)
                self.confirm_id = None
                return
            self.bar.ask_confirm(summary)
            self.panel.log("warn", f"Pide confirmación: {summary}")
        elif kind == "draw":
            self._draw(e)
        elif kind == "act":
            x, y = e.get("x"), e.get("y")
            if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                self.overlay.show_act(float(x), float(y))
        elif kind == "stopped":
            self.steering.reset()
            self.overlay.clear()
            self.bar.confirm_row.hide()
            self.bar.set_status("listening", "Detenido. Dime qué sigue…")
        elif kind == "error":
            self._error(e)

    def _draw(self, e: UiEvent) -> None:
        region, frame, line = e.get("region"), e.get("frame"), e.get("line")
        if not (isinstance(region, list) and isinstance(frame, list) and isinstance(line, str)):
            return
        if len(region) != 4 or len(frame) != 2:
            return
        mapping = draw_lines.Mapping(
            (float(region[0]), float(region[1]), float(region[2]), float(region[3])),
            (int(frame[0]), int(frame[1])),
        )
        item = draw_lines.parse(line, mapping)
        if item is not None:
            self.overlay.apply(item)

    def _error(self, e: UiEvent) -> None:
        code, message = str(e.get("code", "")), str(e.get("message", ""))
        if code == "connection":
            self.bar.set_status("connecting", "Sin conexión con el cerebro, reintentando…")
            return
        if code == "client-restart":
            self.bar.set_status("connecting", "Reconectando…")
            self.panel.log("warn", "El cliente se cerró; lo vuelvo a levantar.")
            return
        self.bar.set_status("error")
        self.bar.show_reply(friendly_error(message or code), "error")
        self.panel.log("fail", friendly_error(message or code))

    def _ready(self, e: UiEvent) -> None:
        """Conectado: guarda los monitores (mismos números que el cliente) y
        reaplica el monitor fijo, que una conversación nueva no recuerda."""
        raw = e.get("displays")
        self.displays = [
            Display(int(d["id"]), float(d["x"]), float(d["y"]), float(d["width"]), float(d["height"]))
            for d in (raw if isinstance(raw, list) else [])
            if isinstance(d, dict)
        ]
        self.panel.set_displays(self.displays, self.settings.display)
        self._mask_bar()  # un cliente nuevo no sabe dónde está la barra
        if self.settings.display:
            self.link.display(self.settings.display)
        mode = "Guía" if e.get("mode") == "guide" else "Hacer"
        provider = str(e.get("provider") or "").split(":", 1)[-1]
        self.panel.set_session(f"Modo {mode} · {provider}")
        self.panel.log("info", f"Conectado. Modo {mode}, modelo {provider}.")

    def _step(self, e: UiEvent) -> None:
        """Cada comando que ejecutó el cliente, como renglón de la actividad."""
        line, ok, error = str(e.get("line", "")), e.get("ok") is True, e.get("error")
        if line.split(" ", 1)[0] in ("done", "say"):
            return  # ya salen como su propio renglón
        said = describe(line)
        if said is None:
            return
        if ok:
            self.panel.log("ok", said)
        else:
            self.panel.log("fail", f"{said} — no se pudo ({error or 'falló'})")

    def quit(self) -> None:
        if self.voice:
            self.voice.stop()
        self.link.quit()
        self.brain.stop()
        Gtk.main_quit()


def main() -> int:
    if os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"):
        print("La app de Linux necesita una sesión X11.", file=sys.stderr)
        return 2
    # El decisor que juzga si una frase iba para el agente corre aquí mismo.
    for name, value in load_keys().items():
        os.environ.setdefault(name, value)
    Keybinder.init()
    # El lanzador (freefall-app) cierra la app por este PID, no buscando texto
    # en los procesos: un pgrep -f atrapa también a la terminal que lo escribe.
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    app = App(load())

    def on_signal() -> bool:
        app.quit()
        return False  # se atiende una sola vez

    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, on_signal)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, on_signal)
    try:
        Gtk.main()
    finally:
        PID_FILE.unlink(missing_ok=True)
    return 0
