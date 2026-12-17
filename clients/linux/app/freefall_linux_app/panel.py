"""El panel que se despliega bajo la barra: modo, monitor, objetivo, limpiar el
contexto y la actividad (lo que el agente está haciendo detrás).

No guarda estado propio más allá de lo que se ve: cada cambio se avisa por
callbacks y la app lo guarda en las preferencias y se lo pasa al cliente.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from .desktop import Display, describe_display  # noqa: E402

MAX_ACTIVITY = 200
# La actividad también queda en un archivo, para revisarla después.
ACTIVITY_LOG = Path.home() / ".local" / "state" / "freefall" / "actividad.log"
OBJECTIVE_SAVE_MS = 700

# Clase CSS de cada tipo de renglón de la actividad (el color del punto).
KINDS = ("you", "plan", "ok", "fail", "said", "done", "info", "warn")


class Panel(Gtk.Box):  # type: ignore[misc]  # PyGObject no trae tipos para mypy
    def __init__(
        self,
        on_mode: Callable[[str], None],
        on_display: Callable[[int], None],
        on_objective: Callable[[str], None],
        on_clear: Callable[[], None],
        on_quit: Callable[[], None],
        on_mic: Callable[[str], None],
        on_focused: Callable[[bool], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.get_style_context().add_class("panel")
        self.on_mode, self.on_display, self.on_objective, self.on_clear = on_mode, on_display, on_objective, on_clear
        self.on_quit = on_quit
        self.on_mic, self.on_focused = on_mic, on_focused
        self._quiet = False
        self._objective_timer = 0
        self._build()

    # ------------------------------------------------------------ armado

    def _title(self, text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0)
        label.get_style_context().add_class("panel-title")
        return label

    def _build(self) -> None:
        row = Gtk.Box(spacing=16)
        mode_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        mode_box.pack_start(self._title("Modo"), False, False, 0)
        segmented = Gtk.Box(spacing=0)
        segmented.get_style_context().add_class("segmented")
        self.guide = Gtk.RadioButton.new_with_label(None, "Guía: explica y señala")
        self.act = Gtk.RadioButton.new_with_label_from_widget(self.guide, "Hacer: lo hace él")
        for b in (self.guide, self.act):
            b.set_mode(False)  # se pinta como botón, no como círculo
            b.connect("toggled", self._mode_toggled)
            segmented.pack_start(b, False, False, 0)
        mode_box.pack_start(segmented, False, False, 0)
        row.pack_start(mode_box, False, False, 0)

        display_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        display_box.pack_start(self._title("Monitor"), False, False, 0)
        self.display = Gtk.ComboBoxText()
        self.display.append("0", "Donde esté el ratón")
        self.display.set_active_id("0")
        self.display.connect("changed", self._display_changed)
        display_box.pack_start(self.display, False, False, 0)
        row.pack_start(display_box, True, True, 0)
        self.pack_start(row, False, False, 0)

        self.pack_start(self._title("Micrófono"), False, False, 0)
        self.mic = Gtk.ComboBoxText()
        self.mic.connect("changed", self._mic_changed)
        self.pack_start(self.mic, False, False, 0)
        self.focused = Gtk.CheckButton(label="Conversación enfocada: todo lo que digo es para él")
        self.focused.set_tooltip_text(
            "Te comprometes a hablar solo del tema: no descarta ninguna frase como plática con alguien más"
        )
        self.focused.connect("toggled", self._focused_toggled)
        self.pack_start(self.focused, False, False, 0)

        self.pack_start(self._title("Objetivo"), False, False, 0)
        self.objective = Gtk.TextView()
        self.objective.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.objective.set_left_margin(10)
        self.objective.set_right_margin(10)
        self.objective.set_top_margin(8)
        self.objective.set_bottom_margin(8)
        self.objective.get_buffer().connect("changed", self._objective_changed)
        frame = Gtk.ScrolledWindow()
        frame.set_size_request(-1, 64)
        frame.get_style_context().add_class("field")
        frame.add(self.objective)
        self.pack_start(frame, False, False, 0)
        hint = Gtk.Label(
            label="Va con cada instrucción para que no se desvíe. Ej.: ayúdame a entender cómo funciona este programa.",
            xalign=0,
        )
        hint.set_line_wrap(True)
        hint.get_style_context().add_class("hint")
        self.pack_start(hint, False, False, 0)

        actions = Gtk.Box(spacing=8)
        clear = Gtk.Button(label="Limpiar contexto")
        clear.set_tooltip_text("Empieza una conversación nueva: olvida lo que se habló y detiene lo que esté haciendo")
        clear.connect("clicked", lambda _b: self.on_clear())
        actions.pack_start(clear, False, False, 0)
        close = Gtk.Button(label="Cerrar Freefall")
        close.set_tooltip_text("Cierra la barra, el micrófono, el cliente y el cerebro")
        close.connect("clicked", lambda _b: self.on_quit())
        actions.pack_start(close, False, False, 0)
        self.session = Gtk.Label(label="", xalign=1)
        self.session.get_style_context().add_class("hint")
        actions.pack_end(self.session, False, False, 0)
        self.pack_start(actions, False, False, 0)

        self.pack_start(self._title("Actividad"), False, False, 0)
        self.activity = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_size_request(-1, 200)
        scroll.get_style_context().add_class("field")
        scroll.add(self.activity)
        self._scroll = scroll
        self.pack_start(scroll, True, True, 0)

    # ------------------------------------------------------------ valores

    def set_values(self, mode: str, display: int, objective: str) -> None:
        """Pone lo guardado sin disparar los callbacks."""
        self._quiet = True
        (self.guide if mode == "guia" else self.act).set_active(True)
        self.display.set_active_id(str(display))
        self.objective.get_buffer().set_text(objective)
        self._quiet = False

    def set_mics(self, sources: list[tuple[str, str]], selected: str, focused: bool) -> None:
        """Llena el selector de micrófono y la casilla de conversación enfocada."""
        self._quiet = True
        self.mic.remove_all()
        for name, label in sources:
            self.mic.append(name or "sistema", label)
        if not self.mic.set_active_id(selected or "sistema"):
            self.mic.set_active_id("sistema")
        self.focused.set_active(focused)
        self._quiet = False

    def _mic_changed(self, combo: Gtk.ComboBoxText) -> None:
        active = combo.get_active_id()
        if not self._quiet and active is not None:
            self.on_mic("" if active == "sistema" else active)

    def _focused_toggled(self, button: Gtk.CheckButton) -> None:
        if not self._quiet:
            self.on_focused(bool(button.get_active()))

    def set_displays(self, displays: list[Display], selected: int) -> None:
        self._quiet = True
        self.display.remove_all()
        self.display.append("0", "Donde esté el ratón")
        for d in displays:
            self.display.append(str(d.id), describe_display(d, displays).capitalize())
        if not self.display.set_active_id(str(selected)):
            self.display.set_active_id("0")
        self._quiet = False

    def set_session(self, text: str) -> None:
        self.session.set_text(text)

    def _mode_toggled(self, button: Gtk.RadioButton) -> None:
        if button.get_active() and not self._quiet:
            self.on_mode("guia" if button is self.guide else "hacer")

    def _display_changed(self, combo: Gtk.ComboBoxText) -> None:
        if not self._quiet and combo.get_active_id() is not None:
            self.on_display(int(combo.get_active_id()))

    def _objective_changed(self, buffer: Gtk.TextBuffer) -> None:
        if self._quiet:
            return
        if self._objective_timer:
            GLib.source_remove(self._objective_timer)
        self._objective_timer = GLib.timeout_add(OBJECTIVE_SAVE_MS, self._save_objective)

    def _save_objective(self) -> bool:
        self._objective_timer = 0
        buffer = self.objective.get_buffer()
        self.on_objective(buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False).strip())
        return False

    # ------------------------------------------------------------ actividad

    def log(self, kind: str, text: str) -> None:
        """Agrega un renglón a la actividad: hora, punto de color y texto."""
        row = Gtk.Box(spacing=8)
        stamp = Gtk.Label(label=time.strftime("%H:%M:%S"), xalign=0)
        stamp.get_style_context().add_class("stamp")
        dot = Gtk.Label(label="●")
        dot.get_style_context().add_class(f"dot-{kind if kind in KINDS else 'info'}")
        label = Gtk.Label(label=text, xalign=0)
        label.set_line_wrap(True)
        label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        label.set_selectable(True)
        label.get_style_context().add_class("line")
        row.pack_start(stamp, False, False, 0)
        row.pack_start(dot, False, False, 0)
        row.pack_start(label, True, True, 0)
        self.activity.pack_start(row, False, False, 0)
        row.show_all()
        self._append_file(kind, text)
        children = self.activity.get_children()
        for old in children[: max(0, len(children) - MAX_ACTIVITY)]:
            self.activity.remove(old)
        GLib.idle_add(self._scroll_to_end)

    def _append_file(self, kind: str, text: str) -> None:
        try:
            ACTIVITY_LOG.parent.mkdir(parents=True, exist_ok=True)
            with ACTIVITY_LOG.open("a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{kind}] {text}\n")
        except OSError:
            pass  # sin archivo la actividad se sigue viendo en el panel

    def _scroll_to_end(self) -> bool:
        adj = self._scroll.get_vadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size())
        return False
