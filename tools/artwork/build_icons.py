"""Render the 48 px status and system menu icons. Requires resvg-py."""
from pathlib import Path

import resvg_py

OUT = Path(__file__).resolve().parents[2] / "ui" / "assets"

SYMBOLS = {
    'menu': '<path d="M3 17L9 7Q10 5 11 7L14 12L16 9Q17 7.5 18 9L23 17ZM4 20H22" />',
    'sound': '<path d="M3 9H7L12 5V19L7 15H3ZM16 9Q19 12 16 15M19 6Q25 12 19 18"/>',
    'muted': '<path d="M3 9H7L12 5V19L7 15H3ZM16 10L21 15M16 15L21 10"/>',
    'wifi': '<path d="M2 8Q12 -1 22 8M5 11Q12 5 19 11M8 14Q12 11 16 14M11.6 17.8h.8" stroke-width="2.5"/>',
    'controls': '<rect x="3" y="4" width="18" height="6" rx="3"/><rect x="3" y="14" width="18" height="6" rx="3"/><circle cx="7" cy="7" r="1.35" fill="white"/><circle cx="17" cy="17" r="1.35" fill="white"/>',
    'sun': '<circle cx="12" cy="12" r="4.5"/><path d="M12 1v3m0 16v3M1 12h3m16 0h3M4.3 4.3l2 2m11.4 11.4l2 2M4.3 19.7l2-2M17.7 6.3l2-2"/>',
    'power': '<path d="M12 2V12M7.5 5Q3 7.5 3 12A9 9 0 1 0 21 12Q21 7.5 16.5 5" />',
}


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for name, paths in SYMBOLS.items():
        svg=f'<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48" viewBox="0 0 24 24"><g stroke="white" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" fill="none">{paths}</g></svg>'
        (OUT/f'{name}.png').write_bytes(resvg_py.svg_to_bytes(svg_string=svg,skip_system_fonts=True))
