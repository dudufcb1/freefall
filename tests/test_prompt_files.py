"""Prompts editables en ~/.config/freefall/prompts: el archivo gana si existe,
si no, el texto del código."""

from pathlib import Path

import pytest

from freefall.brain import prompt, prompt_files


def test_without_files_the_prompt_is_the_one_in_the_code() -> None:
    """Sin archivos del usuario, el prompt de operar es idéntico al de siempre."""
    assert prompt.system_prompt(platform="linux") == prompt._PROMPTS["linux"]


def test_a_user_file_replaces_its_piece(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un guia.md con texto propio reemplaza el modo Guía; el comentario HTML
    del inicio no llega al modelo."""
    monkeypatch.setenv("FREEFALL_PROMPTS_DIR", str(tmp_path))
    (tmp_path / "guia.md").write_text("<!-- nota para mí -->\n\nEres mi maestro de Linux.\n", encoding="utf-8")
    text = prompt.system_prompt(platform="linux", guide=True)
    assert text.startswith("Eres mi maestro de Linux.")
    assert "nota para mí" not in text


def test_operar_template_keeps_its_slots_filled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un operar.md editado sigue recibiendo el sistema, los atajos y la
    sección de dibujos (también editable) en sus huecos."""
    monkeypatch.setenv("FREEFALL_PROMPTS_DIR", str(tmp_path))
    (tmp_path / "operar.md").write_text("Operas {os_name} con {modifier}.\n{draw}\n{shortcuts}", encoding="utf-8")
    (tmp_path / "dibujar-en-pantalla.md").write_text("Marca con cuadros.", encoding="utf-8")
    text = prompt.system_prompt(platform="linux")
    assert text.startswith("Operas Linux con ctrl.")
    assert "Marca con cuadros." in text
    assert "Super key" in text  # los atajos de Linux del código


def test_broken_placeholders_fall_back_to_the_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un hueco desconocido ({nombre}) no deja al agente sin prompt: ese turno
    usa el del código."""
    monkeypatch.setenv("FREEFALL_PROMPTS_DIR", str(tmp_path))
    (tmp_path / "operar.md").write_text("Hola {nombre}", encoding="utf-8")
    assert prompt.system_prompt(platform="linux") == prompt._PROMPTS["linux"]


def test_empty_file_means_use_the_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un archivo vacío o solo con el comentario equivale a no tenerlo."""
    monkeypatch.setenv("FREEFALL_PROMPTS_DIR", str(tmp_path))
    (tmp_path / "guia.md").write_text("<!-- vacío -->\n", encoding="utf-8")
    assert prompt.system_prompt(platform="linux", guide=True) == prompt.system_prompt(platform="linux", guide=True)
    assert "patient teacher" in prompt.system_prompt(platform="linux", guide=True)


def test_export_writes_every_piece_without_overwriting(tmp_path: Path) -> None:
    """export() deja las seis piezas como punto de partida y no pisa lo que el
    usuario ya editó."""
    (tmp_path / "guia.md").write_text("mío", encoding="utf-8")
    written = prompt_files.export(tmp_path)
    assert {p.name for p in written} == {f"{n}.md" for n in prompt_files.PIECES} - {"guia.md"}
    assert (tmp_path / "guia.md").read_text(encoding="utf-8") == "mío"
    assert "{os_name}" in (tmp_path / "operar.md").read_text(encoding="utf-8")
