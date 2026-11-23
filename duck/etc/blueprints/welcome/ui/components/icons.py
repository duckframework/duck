"""
Inline SVG icons for the welcome blueprint, built as components.
"""

from duck.html.components.container import Container


# Icon name -> (native size, svg path markup)
ICONS = {
    "arrow_right": (
        13,
        '<path d="M2.5 6.5h8M7 3l3.5 3.5L7 10" stroke="currentColor" '
        'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>',
    ),
    "arrow_up_right": (
        11,
        '<path d="M2 9L9 2M9 2H4M9 2V7" stroke="currentColor" '
        'stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>',
    ),
    "globe": (
        12,
        '<circle cx="6" cy="6" r="4.5" stroke="currentColor" stroke-width="1.2"/>'
        '<path d="M6 1.5C6 1.5 4 3.5 4 6s2 4.5 2 4.5M6 1.5C6 1.5 8 3.5 8 6s-2 '
        '4.5-2 4.5M1.5 6h9" stroke="currentColor" stroke-width="1.2" '
        'stroke-linecap="round"/>',
    ),
}


def build_icon(name: str, size: int | None = None) -> Container:
    """
    Returns an inline SVG icon component.

    Args:
        name: Key from ICONS.
        size: Rendered size in px. Defaults to the icon's native size.

    Returns:
        A Container rendered as an svg element.
    """
    native, markup = ICONS[name]
    size = size or native

    return Container(
        element="svg",
        props={
            "width": str(size),
            "height": str(size),
            "viewBox": f"0 0 {native} {native}",
            "fill": "none",
            "xmlns": "http://www.w3.org/2000/svg",
            "aria-hidden": "true",
            "style": "flex-shrink:0;",
        },
        inner_html=markup,
    )
