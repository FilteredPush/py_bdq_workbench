"""Inline SVG charts: plain strings, fixed number formatting, no scripts or external files."""

from collections.abc import Mapping, Sequence
from html import escape

# Colour-blind-safe outcome colours; anything else is grey.
COLOURS = {
    "COMPLIANT": "#1b7837",
    "NOT_ISSUE": "#1b7837",
    "NOT_COMPLIANT": "#b2182b",
    "POTENTIAL_ISSUE": "#e08214",
    "AMENDED": "#2166ac",
    "FILLED_IN": "#67a9cf",
    "NOT_AMENDED": "#999999",
    "INTERNAL_PREREQUISITES_NOT_MET": "#8073ac",
    "EXTERNAL_PREREQUISITES_NOT_MET": "#542788",
    "UNABLE_TO_RUN": "#4d4d4d",
    "ERROR": "#000000",
}
OTHER = "#bbbbbb"
_LABEL_WIDTH = 260
_BAR_WIDTH = 480
_ROW = 22


def _n(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _label(text: str, limit: int = 38) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _svg(title: str, width: int, height: int, body: list[str]) -> str:
    head = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" aria-label="{escape(title, quote=True)}">'
        f"<title>{escape(title)}</title>"
    )
    return head + "".join(body) + "</svg>"


def legend(keys: Sequence[str]) -> str:
    cells = [
        f'<span class="key"><svg width="12" height="12" aria-hidden="true">'
        f'<rect width="12" height="12" fill="{COLOURS.get(k, OTHER)}"/></svg> {escape(k)}</span>'
        for k in keys
    ]
    return '<p class="legend">' + " ".join(cells) + "</p>"


def stacked_bars(title: str, rows: Sequence[tuple[str, Mapping[str, int]]]) -> str:
    """One horizontal bar per row, scaled to the row's own total, split by outcome."""
    body: list[str] = []
    for i, (name, counts) in enumerate(rows):
        y = i * _ROW
        total = sum(counts.values())
        body.append(
            f'<text x="{_LABEL_WIDTH - 6}" y="{y + 15}" text-anchor="end" font-size="12">'
            f"{escape(_label(name))}</text>"
        )
        x = 0.0
        for key in sorted(counts):
            if not counts[key]:
                continue
            width = _BAR_WIDTH * counts[key] / total
            body.append(
                f'<rect x="{_n(_LABEL_WIDTH + x)}" y="{y + 3}" width="{_n(width)}" height="16" '
                f'fill="{COLOURS.get(key, OTHER)}"><title>{escape(name)}: {escape(key)} '
                f"{counts[key]} of {total}</title></rect>"
            )
            x += width
        body.append(
            f'<text x="{_LABEL_WIDTH + _BAR_WIDTH + 6}" y="{y + 15}" font-size="12">{total}</text>'
        )
    return _svg(title, _LABEL_WIDTH + _BAR_WIDTH + 60, max(len(rows), 1) * _ROW, body)


def bars(title: str, rows: Sequence[tuple[str, int]], colour: str = "#2166ac") -> str:
    """One horizontal bar per row, scaled to the largest value."""
    top = max((v for _, v in rows), default=0) or 1
    body: list[str] = []
    for i, (name, value) in enumerate(rows):
        y = i * _ROW
        body.append(
            f'<text x="{_LABEL_WIDTH - 6}" y="{y + 15}" text-anchor="end" font-size="12">'
            f"{escape(_label(name))}</text>"
            f'<rect x="{_LABEL_WIDTH}" y="{y + 3}" width="{_n(_BAR_WIDTH * value / top)}" '
            f'height="16" fill="{colour}"><title>{escape(name)}: {value}</title></rect>'
            f'<text x="{_LABEL_WIDTH + _BAR_WIDTH + 6}" y="{y + 15}" font-size="12">{value}</text>'
        )
    return _svg(title, _LABEL_WIDTH + _BAR_WIDTH + 60, max(len(rows), 1) * _ROW, body)
