"""Bar charts as inline SVG, generated on the server. No JavaScript, no external assets.

One series, one hue (the colours live in static/app.css as classes, so light and dark mode
are handled there). Every bar carries a <title> for hover and a printed value, and every
chart on a page sits next to the table it was drawn from.
"""
from __future__ import annotations

from markupsafe import Markup, escape


def fmt_num(value, decimals: int | None = None) -> str:
    """1234567.5 -> '1.234.567,5' (Spanish separators). None -> '—'."""
    if value is None or value == "":
        return "—"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if decimals is None:
        decimals = 0 if float(value).is_integer() else 2
    text = f"{value:,.{decimals}f}"
    return text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def _short(label: str, chars: int) -> str:
    label = " ".join(str(label).split())
    return label if len(label) <= chars else label[: chars - 1] + "…"


def bars_h(items, unit: str = "", label_chars: int = 34, width: int = 640, max_items: int = 30,
           aria: str = "Gráfico de barras") -> Markup:
    """Horizontal bars. items: (label, value) or (label, value, href)."""
    items = [it for it in items if it[1] is not None][:max_items]
    if not items:
        return Markup("")
    top = max(float(it[1]) for it in items) or 1.0
    row, label_w, value_w = 24, min(250, 30 + 7 * min(label_chars, max(len(str(it[0])) for it in items))), 110
    plot_w = width - label_w - value_w
    height = row * len(items) + 6
    out = [f'<svg class="chart chart-h" viewBox="0 0 {width} {height}" role="img" '
           f'aria-label="{escape(aria)}" preserveAspectRatio="xMinYMin meet">']
    for i, item in enumerate(items):
        label, value = str(item[0]), float(item[1])
        href = item[2] if len(item) > 2 else None
        y = 3 + i * row
        w = max(2.0, plot_w * value / top) if value > 0 else 0
        shown = fmt_num(item[1]) + (f" {unit}" if unit else "")
        text = (f'<text class="lbl" x="{label_w - 8}" y="{y + 15}" text-anchor="end">'
                f'{escape(_short(label, label_chars))}</text>')
        if href:
            text = f'<a href="{escape(href)}">{text}</a>'
        out.append(
            f'<g><title>{escape(label)}: {escape(shown)}</title>{text}'
            f'<rect class="bar" x="{label_w}" y="{y + 3}" width="{w:.1f}" height="{row - 8}" rx="3"/>'
            f'<text class="val" x="{label_w + w + 6:.1f}" y="{y + 15}">{escape(shown)}</text></g>'
        )
    out.append(f'<line class="axis" x1="{label_w}" y1="0" x2="{label_w}" y2="{height}"/></svg>')
    return Markup("".join(out))


def bars_v(items, unit: str = "", width: int = 640, height: int = 220,
           aria: str = "Gráfico de columnas") -> Markup:
    """Columns for a short time series. items: (label, value) or (label, value, partial: bool).

    A partial period is drawn hatched and marked with an asterisk under its label, so the
    difference does not depend on colour.
    """
    items = [it for it in items if it[1] is not None]
    if not items:
        return Markup("")
    top = max(float(it[1]) for it in items) or 1.0
    pad_top, pad_bottom, pad_x = 22, 40, 12
    plot_h = height - pad_top - pad_bottom
    slot = (width - 2 * pad_x) / len(items)
    bar_w = min(64.0, slot * 0.7)
    base = pad_top + plot_h
    out = [f'<svg class="chart chart-v" viewBox="0 0 {width} {height}" role="img" '
           f'aria-label="{escape(aria)}" preserveAspectRatio="xMinYMin meet">'
           '<defs><pattern id="hatch" width="6" height="6" patternUnits="userSpaceOnUse" '
           'patternTransform="rotate(45)"><rect class="hatch-bg" width="6" height="6"/>'
           '<line class="hatch-line" x1="0" y1="0" x2="0" y2="6"/></pattern></defs>']
    dense = len(items) > 14
    for i, item in enumerate(items):
        label, value = str(item[0]), float(item[1])
        partial = bool(item[2]) if len(item) > 2 else False
        h = max(2.0, plot_h * value / top) if value > 0 else 0
        x = pad_x + i * slot + (slot - bar_w) / 2
        cx = x + bar_w / 2
        shown = fmt_num(item[1]) + (f" {unit}" if unit else "")
        cls = "bar bar-partial" if partial else "bar"
        out.append(
            f'<g><title>{escape(label)}: {escape(shown)}{" (período parcial)" if partial else ""}</title>'
            f'<rect class="{cls}" x="{x:.1f}" y="{base - h:.1f}" width="{bar_w:.1f}" height="{h:.1f}" rx="3"/>'
        )
        if not dense or i % 3 == 0 or i == len(items) - 1:
            out.append(f'<text class="val" x="{cx:.1f}" y="{base - h - 5:.1f}" text-anchor="middle">'
                       f'{escape(fmt_num(item[1]))}</text>'
                       f'<text class="lbl" x="{cx:.1f}" y="{base + 16}" text-anchor="middle">{escape(label)}</text>')
            if partial:
                out.append(f'<text class="lbl" x="{cx:.1f}" y="{base + 31}" text-anchor="middle">* parcial</text>')
        out.append("</g>")
    out.append(f'<line class="axis" x1="{pad_x}" y1="{base}" x2="{width - pad_x}" y2="{base}"/></svg>')
    return Markup("".join(out))
