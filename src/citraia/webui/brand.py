"""The Citraia logo and name as they appear on screen: a small lemon with a face, and "Citr" + "ai" + "a" with the
"ai" in yellow.

Both are plain strings of SVG and HTML, so they work anywhere a page can show markup: the header, the login card,
the "has stopped" cover and the browser tab's icon. The colours of the name come from CSS (``.lr-brand``,
``.lr-ai`` in ``styles.py``), so the yellow follows the light and dark themes.

Python idea used here: an f-string builds the markup, with a default argument for the size.
"""

from __future__ import annotations

# The lemon, drawn on a 64 x 64 grid: stalk, leaf, body, a highlight, and a happy face.
_LEMON = (
    '<path d="M33 13 C35 7 40 4 44 4" stroke="#8a5a2b" stroke-width="3" fill="none" stroke-linecap="round"/>'
    '<path d="M35 10 C40 2 52 2 56 6 C50 12 42 14 35 10 Z" fill="#4caf3f"/>'
    '<path d="M32 9 C29 9 27.5 11 27.5 13.5 C16 16.5 9 25.5 9 36.5 C9 48.5 19 59 32 59 C45 59 55 48.5 55 36.5 '
    'C55 25.5 48 16.5 36.5 13.5 C36.5 11 35 9 32 9 Z" fill="#F2C400" stroke="#B98A00" stroke-width="2.4"/>'
    '<ellipse cx="22" cy="25" rx="5" ry="3" fill="#fff6b8" opacity=".75" transform="rotate(-30 22 25)"/>'
    '<circle cx="24.5" cy="34" r="6" fill="#fff"/><circle cx="39.5" cy="34" r="6" fill="#fff"/>'
    '<circle cx="25.5" cy="35" r="3" fill="#1b1600"/><circle cx="40.5" cy="35" r="3" fill="#1b1600"/>'
    '<path d="M23 45 Q32 53 41 45" stroke="#1b1600" stroke-width="3" fill="none" stroke-linecap="round"/>'
)


def logo_svg(size: int = 30) -> str:
    """The lemon as an inline SVG ``size`` pixels square."""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 64 64" '
        f'aria-hidden="true">{_LEMON}</svg>'
    )


def wordmark_html(size: int = 30) -> str:
    """The lemon and the name, as markup: the ``ai`` in the middle is the yellow part."""
    return (
        f'<span class="lr-brand">{logo_svg(size)}'
        '<span class="lr-brand-name">Citr<span class="lr-ai">ai</span>a</span></span>'
    )


# Its own piece of CSS, because the login page does not load the app's main stylesheet. The "ai" is a deeper gold on
# the light theme, where the bright yellow of the logo would be hard to read, and the bright yellow on dark.
BRAND_CSS = """
.lr-brand { display: inline-flex; align-items: center; gap: 8px; white-space: nowrap; }
.lr-brand svg { flex: none; }
.lr-brand-name { font-weight: 700; font-size: 1.3em; letter-spacing: 0.2px; line-height: 1; }
.lr-ai { color: #d19b00; }
body.body--dark .lr-ai { color: #f2c400; }
"""

# The browser tab's icon: the same lemon (NiceGUI takes a string that starts with "<svg" as the icon itself).
FAVICON = logo_svg(64)
