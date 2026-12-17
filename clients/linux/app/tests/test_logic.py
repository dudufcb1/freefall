"""Pruebas de la lógica pura de la app de Linux (sin abrir ventanas)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from freefall_linux_app import draw_lines, markup, settings
from freefall_linux_app.app import norm
from freefall_linux_app.voice import SpeechGate, Transcript

# Un cuadro de 800x450 que muestra el monitor de 1600x900 en (1600, 0): cada
# pixel del cuadro vale 2 del escritorio y todo se recorre 1600 a la derecha.
MAP = draw_lines.Mapping((1600.0, 0.0, 1600.0, 900.0), (800, 450))


def test_box_maps_frame_pixels_to_desktop_with_label_and_options() -> None:
    """Un recuadro del cuadro se convierte a coordenadas del escritorio, con
    su etiqueta, su id, su color y `keep`."""
    s = draw_lines.parse('box 10 20 100 50 "Guardar" @save color=red keep', MAP)
    assert isinstance(s, draw_lines.Shape)
    assert s.points == ((1621.0, 41.0),)
    assert s.size == (200.0, 100.0)
    assert (s.text, s.id, s.color, s.keep) == ("Guardar", "save", "#ff453a", True)


def test_highlight_is_a_box_and_element_lines_are_skipped() -> None:
    """`highlight` se pinta como `box`; una línea con `#N` (solo existe en modo
    privado) no se puede ubicar en pantalla completa y se ignora."""
    s = draw_lines.parse("highlight 0 0 10 10", MAP)
    assert isinstance(s, draw_lines.Shape) and s.verb == "box"
    assert draw_lines.parse('box #3 "Botón"', MAP) is None


def test_pen_moves_are_relative_and_text_keeps_escapes() -> None:
    """La tinta (`pen`) empieza en X Y y cada par siguiente es un movimiento
    relativo; el texto entre comillas respeta comillas y saltos escapados."""
    s = draw_lines.parse("pen 10 10 5 0 0 5", MAP)
    assert isinstance(s, draw_lines.Shape)
    assert s.points == ((1621.0, 21.0), (1631.0, 21.0), (1631.0, 31.0))
    card = draw_lines.parse('card 1 1 "dice \\"hola\\"\\nadiós"', MAP)
    assert isinstance(card, draw_lines.Shape) and card.text == 'dice "hola"\nadiós'


def test_answer_without_place_and_clear_and_erase() -> None:
    """`answer` sin lugar queda sin puntos (la capa lo pone bajo la barra) y
    siempre se queda; `clear` y `erase @id` son órdenes, no figuras."""
    a = draw_lines.parse('answer "# Hecho\\n- uno"', MAP)
    assert isinstance(a, draw_lines.Shape) and a.points == () and a.keep
    assert isinstance(draw_lines.parse("clear", MAP), draw_lines.Clear)
    e = draw_lines.parse("erase @save", MAP)
    assert isinstance(e, draw_lines.Erase) and e.id == "save"


def test_markdown_becomes_pango_markup_without_links() -> None:
    """Títulos en negrita, viñetas, código y negritas; las ligas quedan como
    texto y los símbolos de marcado se escapan."""
    out = markup.from_markdown("# Paso\n- abre **Ajustes**\n[aquí](http://x) <ojo> `cmd`")
    assert '<span size="large" weight="bold">Paso</span>' in out
    assert "•  abre <b>Ajustes</b>" in out
    assert "aquí &lt;ojo&gt;" in out and "http" not in out
    assert '<span background="#28241e14">cmd</span>' in out


def test_transcript_closes_phrase_on_end_token() -> None:
    """Los tokens finales se acumulan, el parcial se reemplaza en cada mensaje
    y `<end>` entrega la frase completa."""
    t = Transcript()
    assert t.apply([{"text": "abre ", "is_final": True}, {"text": "la calcu", "is_final": False}]) == []
    assert t.text() == "abre la calcu"
    done = t.apply([{"text": "la calculadora", "is_final": True}, {"text": "<end>", "is_final": True}])
    assert done == ["abre la calculadora"]
    assert t.text() == ""


def test_speech_gate_follows_background_noise() -> None:
    """Con ruido de fondo el umbral sube: un nivel que en un cuarto callado
    cuenta como voz deja de contar en uno ruidoso. Uno muy por encima sí cuenta."""
    gate = SpeechGate()
    assert gate.is_speech(450)
    for _ in range(300):
        gate.is_speech(240)  # ruido de fondo, debajo del mínimo
    assert not gate.is_speech(450)
    assert gate.is_speech(900)


def test_norm_compares_spoken_words_without_accents_or_punctuation() -> None:
    """Lo dictado llega con mayúsculas, acentos y puntos: "¡Sí!" es "si"."""
    assert norm("¡Sí!") == "si"
    assert norm("  Para.  ") == "para"


def test_settings_ignore_values_of_the_wrong_type(tmp_path: Path) -> None:
    """Un valor con tipo equivocado o fuera de opciones se ignora y queda el
    de fábrica; los válidos se respetan. Sin archivo, se crea."""
    path = tmp_path / "linux-app.json"
    assert settings.load(path).hotkey == "<Ctrl><Alt>space" and path.exists()
    path.write_text(json.dumps({"mouse_speed": "rápido", "confirm": "approve", "corner": "abajo", "voice": False}))
    s = settings.load(path)
    assert (s.mouse_speed, s.confirm, s.corner, s.voice) == (2500, "approve", "center", False)


def test_smart_confirm_lets_typing_through_but_not_risky_clicks() -> None:
    """En modo "smart" se aprueba solo lo que es teclear; un clic marcado como
    riesgoso por el decisor (un botón Enviar) se le pregunta al usuario."""
    from freefall_linux_app.app import only_typing

    assert only_typing('type "hola\\nadiós"')
    assert only_typing("press return (the focused element is unknown)")
    assert not only_typing('click 600 300 (button "Enviar")')


@pytest.mark.parametrize("line", ["", "box 1 2", "bogus 1 2 3", "erase"])
def test_incomplete_or_unknown_lines_are_skipped(line: str) -> None:
    """Una línea incompleta o un verbo desconocido no pinta nada."""
    assert draw_lines.parse(line, MAP) is None


def test_steering_merges_a_correction_into_the_running_task() -> None:
    """Lo que se dice mientras el agente trabaja se suma a la orden original;
    terminada la tarea, lo siguiente vuelve a ser una orden nueva."""
    from freefall_linux_app.steering import Steering

    s = Steering()
    assert s.compose("dile a mi novia que se cuide", now=0) == "dile a mi novia que se cuide"
    s.task("active", now=1)
    merged = s.compose("el WhatsApp está en mi navegador", now=5)
    assert merged.startswith("dile a mi novia que se cuide\n")
    assert "- el WhatsApp está en mi navegador" in merged
    s.task("done", now=10)
    assert s.compose("abre la calculadora", now=12) == "abre la calculadora"


def test_steering_continues_a_task_cut_short_but_not_after_a_stop() -> None:
    """Si la tarea se cortó sin terminar, la aclaración que llega pronto la
    continúa; si pasó mucho rato o el usuario dijo "para", es nueva."""
    from freefall_linux_app.steering import FOLLOW_UP_S, Steering

    s = Steering()
    s.compose("mándale el reporte a Renata", now=0)
    s.task("active", now=0)
    s.task("stopped", now=10)
    assert s.compose("está en la carpeta Descargas", now=20).startswith("mándale el reporte a Renata")
    s.task("stopped", now=21)
    assert s.compose("otra cosa", now=21 + FOLLOW_UP_S + 1) == "otra cosa"
    s.reset()
    assert s.compose("nada que ver", now=200) == "nada que ver"


def test_desktop_context_lists_windows_by_monitor_and_tells_how_to_orient() -> None:
    """El mapa dice qué monitor ve el agente y qué hay abierto en cada uno; en
    modo Hacer le pide ir a lo ya abierto, en Guía que avise si está en otro lado."""
    from freefall_linux_app.desktop import Display, WindowInfo, context_block, describe_display

    left, right = Display(1, 0, 0, 1600, 900), Display(2, 1600, 0, 1600, 900)
    assert describe_display(right, [left, right]) == "monitor 2 (derecha, 1600×900)"
    windows = [WindowInfo("Google-chrome", "WhatsApp", 2, True, False), WindowInfo("Nemo", "Descargas", 1, False, True)]
    acting = context_block(left, [left, right], windows, acting=True)
    assert "Estás viendo el monitor 1 (izquierda, 1600×900)" in acting
    assert "- monitor 2: Google-chrome — «WhatsApp» (al frente)" in acting
    assert "(minimizada)" in acting and "ctrl+shift+a" in acting
    guide = context_block(left, [left, right], windows, acting=False)
    assert "ctrl+shift+a" not in guide and "en vez de adivinar" in guide


def test_activity_tells_commands_in_spanish() -> None:
    """La actividad cuenta lo que hizo el agente sin coordenadas: señalar,
    responder, presionar; las esperas no se muestran."""
    from freefall_linux_app.activity import describe

    assert describe('point 31 51 "Archivo"') == "Señaló: «Archivo»"
    assert describe('answer "1. Abre Archivo\\n2. Guardar"') == "Respondió: 1. Abre Archivo\n2. Guardar"
    assert describe("press ctrl+shift+s") == "Presionó ctrl+shift+s"
    assert describe('step 2 10 10 "Guardar"') == "Paso 2: «Guardar»"
    assert describe("wait 500") is None
    assert describe("algo raro 1 2") == "algo raro 1 2"


def test_judge_sees_the_objective_and_the_running_task() -> None:
    """El filtro recibe el objetivo y la tarea junto con la frase, para no
    descartar una aclaración como "no, de las largas"; sin contexto, solo la frase."""
    from freefall_linux_app.judge import judge_text

    text = judge_text("no, de las que son largas", "Objetivo de la sesión: lavadoras de cubeta")
    assert "lavadoras de cubeta" in text and "«no, de las que son largas»" in text
    assert "aclaración" in text
    assert judge_text("abre la calculadora", "") == "abre la calculadora"
