"""La barra de arriba: escribir o ver lo que oye, el estado, el micrófono, el
botón de parar, la última respuesta y las confirmaciones.

No toma el foco mientras el agente trabaja: si lo tuviera, las teclas que el
agente manda caerían en la barra. Solo lo toma cuando la abres con el atajo
para escribir, y al mandar la instrucción se lo regresa a tu ventana.
"""

from __future__ import annotations

import math
import subprocess
from collections.abc import Callable

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from .panel import Panel  # noqa: E402

WIDTH = 580
TOP = 14

CSS = b"""
window.freefall-bar { background: transparent; }
.pill, .reply, .panel {
  background: rgba(251, 250, 247, 0.97);
  border: 1px solid rgba(40, 36, 30, 0.12);
  box-shadow: 0 6px 18px rgba(40, 36, 30, 0.10);
  color: #2b2a28;
}
.pill { border-radius: 24px; padding: 4px 6px 4px 14px; }
.pill entry {
  background: transparent; border: none; box-shadow: none;
  color: #2b2a28; font-size: 15px; caret-color: #2b2a28;
}
.pill entry:focus { box-shadow: none; }
.pill button {
  background: transparent; border: none; box-shadow: none;
  border-radius: 18px; min-width: 34px; min-height: 34px; color: #57534e;
}
.pill button:hover { background: rgba(40, 36, 30, 0.07); }
.pill button.stop:hover { background: rgba(220, 70, 60, 0.16); }
.pill button.open { background: rgba(40, 36, 30, 0.08); }
.reply { border-radius: 14px; padding: 10px 14px; font-size: 13px; }
.reply.hearing { color: #8a857d; }
.reply.error { color: #b4382c; }
.confirm button {
  border-radius: 12px; padding: 4px 14px; border: 1px solid rgba(40, 36, 30, 0.16);
  box-shadow: none; background: #fbfaf7; color: #2b2a28;
}
.confirm button.yes { background: #2f6fde; color: #ffffff; border-color: #2f6fde; }
.panel { border-radius: 16px; padding: 14px 16px; }
.panel-title { font-family: Serif; font-weight: bold; font-size: 14px; color: #2b2a28; }
.panel .hint, .panel .stamp { color: #8a857d; font-size: 11px; }
.panel .field { border: 1px solid rgba(40, 36, 30, 0.14); border-radius: 10px; background: #ffffff; }
.panel textview, .panel textview text { background: #ffffff; color: #2b2a28; font-size: 13px; }
.panel button, .panel combobox button {
  border-radius: 10px; border: 1px solid rgba(40, 36, 30, 0.16); box-shadow: none;
  background: #ffffff; color: #2b2a28; padding: 4px 12px;
}
.segmented button:first-child { border-radius: 10px 0 0 10px; }
.segmented button:last-child { border-radius: 0 10px 10px 0; border-left: none; }
.segmented button:checked { background: #ece8df; font-weight: bold; }
.panel .line { font-size: 12px; color: #2b2a28; }
.dot-you { color: #2f6fde; } .dot-plan { color: #a07cd8; } .dot-ok { color: #3c9a5f; }
.dot-fail { color: #c8463a; } .dot-said { color: #d08a2e; } .dot-done { color: #3c9a5f; }
.dot-info { color: #a8a29a; } .dot-warn { color: #c8463a; }
"""

STATUS_COLORS = {
    "connecting": (0.66, 0.64, 0.60),
    "listening": (0.24, 0.60, 0.37),
    "hearing": (0.18, 0.44, 0.87),
    "working": (0.82, 0.54, 0.18),
    "muted": (0.66, 0.64, 0.60),
    "confirm": (0.85, 0.68, 0.10),
    "error": (0.78, 0.27, 0.23),
}


class Bar(Gtk.Window):  # type: ignore[misc]  # PyGObject no trae tipos para mypy
    def __init__(
        self,
        on_submit: Callable[[str], None],
        on_stop: Callable[[], None],
        on_mic: Callable[[bool], None],
        on_confirm: Callable[[bool], None],
        corner: str,
        panel: Panel,
    ) -> None:
        super().__init__(title="Freefall")
        self.on_submit, self.on_stop, self.on_mic, self.on_confirm = on_submit, on_stop, on_mic, on_confirm
        self.corner = corner
        self.status = "connecting"
        self.mic_on = True
        self._previous_window: str | None = None
        self.panel = panel
        self._setup_window()
        self._build()
        self.set_status("connecting", "Conectando…")

    # ------------------------------------------------------------ ventana

    def _setup_window(self) -> None:
        self.get_style_context().add_class("freefall-bar")
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        visual = self.get_screen().get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)
        self.set_app_paintable(True)
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.UTILITY)
        self.set_accept_focus(False)
        self.stick()
        self.set_default_size(WIDTH, -1)

    def _build(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        pill = Gtk.Box(spacing=6)
        pill.get_style_context().add_class("pill")
        handle = Gtk.EventBox()
        self.dot = Gtk.DrawingArea()
        self.dot.set_size_request(12, 34)
        self.dot.connect("draw", self._draw_dot)
        handle.add(self.dot)
        handle.connect("button-press-event", self._drag)
        pill.pack_start(handle, False, False, 0)
        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("Dile qué hacer…")
        self.entry.connect("activate", self._submit)
        self.entry.connect("key-press-event", self._entry_key)
        pill.pack_start(self.entry, True, True, 0)
        self.mic = self._icon_button("audio-input-microphone-symbolic", "Micrófono (Ctrl+D)", self._toggle_mic)
        pill.pack_start(self.mic, False, False, 0)
        self.panel_button = self._icon_button("open-menu-symbolic", "Modo, monitor, objetivo y actividad", self._toggle_panel)
        pill.pack_start(self.panel_button, False, False, 0)
        stop = self._icon_button("media-playback-stop-symbolic", "Parar (Esc dos veces)", lambda _b: self.on_stop())
        stop.get_style_context().add_class("stop")
        pill.pack_start(stop, False, False, 0)
        box.pack_start(pill, False, False, 0)

        self.reply = Gtk.Label(xalign=0)
        self.reply.set_line_wrap(True)
        self.reply.set_max_width_chars(70)
        self.reply.get_style_context().add_class("reply")
        self.reply.set_no_show_all(True)
        box.pack_start(self.reply, False, False, 0)

        self.confirm_row = Gtk.Box(spacing=8)
        self.confirm_row.get_style_context().add_class("confirm")
        self.confirm_row.set_halign(Gtk.Align.END)
        no = Gtk.Button(label="No")
        no.connect("clicked", lambda _b: self._answer(False))
        yes = Gtk.Button(label="Sí, hazlo")
        yes.get_style_context().add_class("yes")
        yes.connect("clicked", lambda _b: self._answer(True))
        self.confirm_row.pack_start(no, False, False, 0)
        self.confirm_row.pack_start(yes, False, False, 0)
        self.confirm_row.set_no_show_all(True)
        box.pack_start(self.confirm_row, False, False, 0)

        self.revealer = Gtk.Revealer()
        self.revealer.set_transition_type(Gtk.RevealerTransitionType.NONE)
        self.revealer.add(self.panel)
        self.panel.objective.connect("button-press-event", self._take_focus)
        box.pack_start(self.revealer, False, False, 0)
        self.add(box)

    def _icon_button(self, icon: str, tip: str, cb: Callable[[Gtk.Button], None]) -> Gtk.Button:
        b = Gtk.Button.new_from_icon_name(icon, Gtk.IconSize.BUTTON)
        b.set_tooltip_text(tip)
        b.set_relief(Gtk.ReliefStyle.NONE)
        b.connect("clicked", cb)
        return b

    def place(self) -> None:
        """Arriba al centro, o en la esquina elegida, del monitor principal."""
        display = Gdk.Display.get_default()
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        geo = monitor.get_geometry()
        if self.corner == "left":
            x = geo.x + 16
        elif self.corner == "right":
            x = geo.x + geo.width - WIDTH - 16
        else:
            x = geo.x + (geo.width - WIDTH) // 2
        self.move(x, geo.y + TOP)

    def answer_center_x(self) -> float:
        """El centro horizontal de la barra: ahí se centra la tarjeta de respuesta."""
        x, _ = self.get_position()
        width, _ = self.get_size()
        return float(x + width / 2)

    def answer_anchor(self) -> float:
        """Debajo de la barra: ahí va la tarjeta de respuesta sin lugar propio."""
        _, y = self.get_position()
        _, height = self.get_size()
        return float(y + height + 12)

    # ------------------------------------------------------------ estado

    def set_status(self, status: str, placeholder: str | None = None) -> None:
        self.status = status
        if placeholder:
            self.entry.set_placeholder_text(placeholder)
        self.dot.queue_draw()

    def show_reply(self, text: str, kind: str = "") -> None:
        ctx = self.reply.get_style_context()
        for k in ("hearing", "error"):
            ctx.remove_class(k)
        if kind:
            ctx.add_class(kind)
        self.reply.set_text(text)
        self.reply.set_visible(bool(text))
        self.resize(WIDTH, 1)

    def ask_confirm(self, summary: str) -> None:
        self.show_reply(f"¿Lo hago?  {summary}")
        # show_all no entra a un widget con no_show_all: se muestran a mano.
        for child in self.confirm_row.get_children():
            child.show()
        self.confirm_row.show()
        self.set_status("confirm", "Esperando que confirmes (di sí o no)…")

    def _answer(self, approved: bool) -> None:
        self.confirm_row.hide()
        self.on_confirm(approved)

    def confirming(self) -> bool:
        return bool(self.confirm_row.get_visible())

    def set_mic(self, on: bool) -> None:
        self.mic_on = on
        icon = "audio-input-microphone-symbolic" if on else "microphone-disabled-symbolic"
        self.mic.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))

    def _toggle_mic(self, _b: Gtk.Button | None = None) -> None:
        self.set_mic(not self.mic_on)
        self.on_mic(self.mic_on)

    def _draw_dot(self, area: Gtk.DrawingArea, cr: cairo.Context[cairo.Surface]) -> bool:
        r, g, b = STATUS_COLORS.get(self.status, STATUS_COLORS["connecting"])
        h = area.get_allocated_height()
        cr.set_source_rgb(r, g, b)
        cr.arc(6, h / 2, 5, 0, 2 * math.pi)
        cr.fill()
        return True

    def _drag(self, _w: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button == 1:
            self.begin_move_drag(event.button, int(event.x_root), int(event.y_root), event.time)
        return True

    # ------------------------------------------------------------ foco y escritura

    def panel_open(self) -> bool:
        return bool(self.revealer.get_reveal_child())

    def _toggle_panel(self, _b: Gtk.Button | None = None) -> None:
        """Abre o cierra el panel. Abierto recibe teclas (para escribir el
        objetivo); al cerrarlo, el foco regresa a la ventana de antes."""
        opening = not self.panel_open()
        ctx = self.panel_button.get_style_context()
        if opening:
            ctx.add_class("open")
            self.revealer.set_reveal_child(True)
        else:
            ctx.remove_class("open")
            self.revealer.set_reveal_child(False)
            self.resize(WIDTH, 1)
            self.release_focus()

    def _take_focus(self, _w: Gtk.Widget, _e: Gdk.EventButton) -> bool:
        """Clic en el objetivo: la barra recibe teclas hasta que cierres el panel
        o mandes una instrucción."""
        if not self.get_accept_focus():
            self._previous_window = _active_window()
            self.set_accept_focus(True)
            self.present_with_time(Gtk.get_current_event_time() or Gdk.CURRENT_TIME)
            GLib.timeout_add(60, lambda: (self.panel.objective.grab_focus(), False)[1])
        return False

    def toggle_typing(self) -> None:
        """El atajo: abre la barra para escribir; si ya estaba escribiendo, la suelta."""
        if self.entry.has_focus() and self.is_active():
            self.release_focus()
            return
        self._previous_window = _active_window()
        self.set_accept_focus(True)
        self.show_all()
        self.present_with_time(Gtk.get_current_event_time() or Gdk.CURRENT_TIME)
        GLib.timeout_add(60, self._grab)

    def _grab(self) -> bool:
        self.get_window().focus(Gdk.CURRENT_TIME)
        self.entry.grab_focus()
        return False

    def release_focus(self) -> None:
        """Deja de recibir teclas y le regresa el foco a la ventana de antes.
        El panel puede quedarse a la vista sin el foco: así las teclas que
        manda el agente nunca caen en la barra."""
        self.set_accept_focus(False)
        if self._previous_window:
            subprocess.run(
                ["xdotool", "windowactivate", "--sync", self._previous_window],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
                check=False,
            )

    def _submit(self, _e: Gtk.Entry) -> None:
        text = self.entry.get_text().strip()
        self.entry.set_text("")
        self.release_focus()
        if text:
            self.on_submit(text)

    def _entry_key(self, _w: Gtk.Widget, event: Gdk.EventKey) -> bool:
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if ctrl and event.keyval in (Gdk.KEY_d, Gdk.KEY_D):
            self._toggle_mic()
            return True
        if event.keyval == Gdk.KEY_Escape and not self.entry.get_text():
            self.release_focus()
            return True
        return False


def _active_window() -> str | None:
    try:
        out = subprocess.run(["xdotool", "getactivewindow"], capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    wid = out.stdout.strip()
    return wid if wid.isdigit() else None
