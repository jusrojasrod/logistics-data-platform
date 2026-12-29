"""Paleta y estilo base de las dos páginas del ensayo.

Los colores solo se escriben en ``PALETTE`` y, los del tema oscuro del README, en ``DARK_PALETTE``.
El CSS los usa como variables; los gráficos SVG, con su valor. ``CONTRAST_PAIRS`` reúne las
parejas de texto o gráfico y fondo que usan las páginas.
"""

from __future__ import annotations

PALETTE: dict[str, str] = {
    "white": "#ffffff",
    "soft": "#f3f6f9",
    "ink": "#14202e",
    "body": "#46525f",
    "muted": "#56616e",
    "line": "#dfe4ea",
    "frame": "#cfd7df",
    # Serie principal, enlaces y foco sobre fondo claro.
    "blue": "#1f5fa8",
    # Lo que hay que mirar.
    "orange": "#c2501a",
    "orange-text": "#a8430f",
    "band": "#fbeee6",
    # Resto de barras.
    "grey": "#8593a3",
    # Cabecera.
    "navy": "#0c2238",
    "navy-line": "#6f87a0",
    "navy-text": "#e4ebf2",
    "navy-key": "#dbe4ec",
    "navy-sub": "#cfdae5",
    # Estados de la página técnica.
    "bad": "#a4260f",
    "unknown": "#7a5200",
    "notice": "#fff8eb",
    "notice-line": "#b45309",
}

# Los colores de los dibujos del README sobre fondo oscuro. Las páginas no los usan.
DARK_PALETTE: dict[str, str] = {
    "white": "#0d1117",
    "ink": "#e6edf3",
    "muted": "#9aa7b4",
    "line": "#30363d",
    "blue": "#6cb0ff",
    "orange": "#f0883e",
    "orange-text": "#ffa657",
    "band": "#2d1f14",
    "grey": "#75828f",
}

TEXT_CONTRAST = 4.5
GRAPHIC_CONTRAST = 3.0

# Color, fondo y contraste mínimo.
CONTRAST_PAIRS: tuple[tuple[str, str, float], ...] = (
    ("ink", "white", TEXT_CONTRAST),
    ("ink", "soft", TEXT_CONTRAST),
    ("ink", "notice", TEXT_CONTRAST),
    ("body", "white", TEXT_CONTRAST),
    ("body", "soft", TEXT_CONTRAST),
    ("muted", "white", TEXT_CONTRAST),
    ("muted", "soft", TEXT_CONTRAST),
    ("muted", "notice", TEXT_CONTRAST),
    ("blue", "white", TEXT_CONTRAST),
    ("blue", "soft", TEXT_CONTRAST),
    ("blue", "notice", TEXT_CONTRAST),
    ("orange-text", "band", TEXT_CONTRAST),
    ("orange-text", "white", TEXT_CONTRAST),
    ("bad", "white", TEXT_CONTRAST),
    ("unknown", "white", TEXT_CONTRAST),
    ("white", "navy", TEXT_CONTRAST),
    ("navy-text", "navy", TEXT_CONTRAST),
    ("navy-key", "navy", TEXT_CONTRAST),
    ("navy-sub", "navy", TEXT_CONTRAST),
    # Barras, líneas, puntos y foco.
    ("grey", "white", GRAPHIC_CONTRAST),
    ("blue", "band", GRAPHIC_CONTRAST),
    ("orange", "white", GRAPHIC_CONTRAST),
    ("orange", "band", GRAPHIC_CONTRAST),
    ("navy-line", "navy", GRAPHIC_CONTRAST),
    ("notice-line", "notice", GRAPHIC_CONTRAST),
)


def _luminance(color: str) -> float:
    """Luminancia relativa de un color ``#rrggbb``, según WCAG 2."""
    channels = [int(color[start : start + 2], 16) / 255 for start in (1, 3, 5)]
    red, green, blue = (
        value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        for value in channels
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first: str, second: str) -> float:
    """Razón de contraste entre dos colores, de 1 a 21."""
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


VARIABLES = " ".join(f"--{name}: {color};" for name, color in PALETTE.items())

STYLE = (
    f":root {{ color-scheme: light; {VARIABLES} }}"
    + """
* { box-sizing: border-box; }
body { margin: 0; color: var(--ink); background: var(--white);
  font: 17px/1.6 system-ui, -apple-system, "Segoe UI", Roboto, Arial, sans-serif; }
h1, h2 { margin: 0; font-family: Georgia, "Times New Roman", serif; font-weight: 400;
  text-wrap: balance; }
a { color: var(--blue); }
a:focus-visible, summary:focus-visible { outline: 3px solid var(--blue); outline-offset: 3px; }
.w { max-width: 1120px; margin: 0 auto; padding: 0 24px; }
.hero { color: var(--white); background: var(--navy); padding: 28px 0 56px; }
.hero a { color: var(--white); }
.hero a:focus-visible { outline-color: var(--white); }
.hero h1 { max-width: 21em; font-size: clamp(30px, 4.6vw, 50px); line-height: 1.16; }
.hero .sub { max-width: 40em; margin: 20px 0 0; color: var(--navy-sub); font-size: 19px; }
.warn { margin: 0 0 48px; padding: 10px 14px; color: var(--navy-text); font-size: 15px;
  border: 1px solid var(--navy-line); border-radius: 6px; }
.warn b { color: var(--white); }
.btn { display: inline-block; padding: 12px 20px; color: var(--white); background: var(--navy);
  border-radius: 6px; font-weight: 600; text-decoration: none; }
figure { margin: 0; }
table { border-collapse: collapse; font-variant-numeric: tabular-nums; }
th, td { border-bottom: 1px solid var(--line); }
summary { padding: 6px 0; color: var(--blue); font-size: 15px; cursor: pointer; }
@media (max-width: 520px) {
  .w { padding: 0 16px; }
  .warn { margin-bottom: 32px; }
}
@media print {
  .hero { padding: 0; background: var(--white); }
  /* Más fuerte que cualquier color de la cabecera: en papel el fondo es blanco. */
  .hero, .hero * { color: var(--ink) !important; }
  h1, h2, h3 { break-after: avoid; }
  figure, img, svg, tr { break-inside: avoid; }
  summary { display: none; }
}
"""
)
