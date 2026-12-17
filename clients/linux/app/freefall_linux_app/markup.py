"""Markdown sencillo de la respuesta escrita a marcado de Pango (lo que GTK
sabe pintar): títulos, listas, negritas, cursivas y código. Las ligas quedan
como su texto: nada en la capa abre una página de un clic.
"""

from __future__ import annotations

import re
from html import escape

_LINK = re.compile(r"\[([^\]\n]*)\]\(([^)\n]*)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?!\*)")
_CODE = re.compile(r"`([^`\n]+)`")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^\s*[-*+]\s+(.*)$")
_NUMBERED = re.compile(r"^\s*(\d+)[.)]\s+(.*)$")


def inline(text: str) -> str:
    """Escapa el texto y convierte el formato de una línea."""
    text = _LINK.sub(r"\1", text)
    out = escape(text, quote=False)
    out = _CODE.sub(r'<span background="#28241e14">\1</span>', out)
    out = _BOLD.sub(r"<b>\1</b>", out)
    out = _ITALIC.sub(r"<i>\1</i>", out)
    return out


def from_markdown(md: str) -> str:
    lines: list[str] = []
    in_code = False
    for raw in md.replace("\r\n", "\n").split("\n"):
        if raw.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            lines.append(f'<span background="#28241e14">{escape(raw, quote=False)}</span>')
            continue
        if m := _HEADING.match(raw):
            size = "large" if len(m.group(1)) <= 2 else "medium"
            lines.append(f'<span size="{size}" weight="bold">{inline(m.group(2))}</span>')
        elif m := _BULLET.match(raw):
            lines.append(f"  •  {inline(m.group(1))}")
        elif m := _NUMBERED.match(raw):
            lines.append(f"  {m.group(1)}.  {inline(m.group(2))}")
        else:
            lines.append(inline(raw))
    return "\n".join(lines).strip()
