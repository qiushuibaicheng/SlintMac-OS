"""Build static Dock textures off-device. Only needed to redesign icons (pip install resvg-py)."""
from pathlib import Path
from math import sin,cos,pi
import resvg_py

OUT = Path(__file__).with_name("assets")
OUT.mkdir(exist_ok=True)
shape='M64 3 C110 3 125 9 125 64 S110 125 64 125 3 119 3 64 18 3 64 3Z'
def icon(name,top,bottom,art):
    svg=f'''<svg xmlns="http://www.w3.org/2000/svg" width="192" height="192" viewBox="0 0 128 128">
    <defs>
      <linearGradient id="color" x2="0" y2="1"><stop stop-color="{top}"/><stop offset="1" stop-color="{bottom}"/></linearGradient>
      <linearGradient id="rim" x2="0" y2="1"><stop stop-color="white" stop-opacity=".75"/><stop offset=".5" stop-color="white" stop-opacity=".1"/><stop offset="1" stop-color="#001028" stop-opacity=".3"/></linearGradient>
      <linearGradient id="metal" x2="0" y2="1"><stop stop-color="#ffffff"/><stop offset="1" stop-color="#b3c0da"/></linearGradient>
      <clipPath id="frame"><path d="{shape}"/></clipPath>
    </defs>
    <path d="{shape}" transform="translate(0 2)" fill="#02071e" opacity=".26"/>
    <path d="{shape}" fill="url(#color)"/>
    <g clip-path="url(#frame)" stroke-linecap="round" stroke-linejoin="round">{art}</g>
    <path d="{shape}" stroke="url(#rim)" stroke-width="2.2" fill="none"/>
    </svg>'''
    (OUT/f'{name}.png').write_bytes(resvg_py.svg_to_bytes(svg_string=svg,skip_system_fonts=True))

icon("home","#4da6ff","#1d48cd",'''
    <circle cx="88" cy="40" r="17" fill="#ffedac"/>
    <path d="M-5 55Q28 29 66 66Q96 98 132 43V132H-5Z" fill="#c5eeff"/>
    <path d="M0 78Q17 41 63 81Q93 107 130 58V135H0Z" fill="#4de7ef"/>
    <path d="M-3 77Q24 97 58 75T134 74V136H-3Z" fill="#0283f9"/>
    <path d="M-4 87Q20 62 69 90Q102 105 134 80V133H-4Z" fill="#153bc1"/>
    <path d="M-1 106Q32 116 70 98Q111 77 135 100V132H0Z" fill="#0a2370"/>
''')
grid=''.join(f'<path d="M{i} 21 V107 M21 {i} H107" stroke="#84adc3" stroke-opacity=".25" stroke-width="1"/>' for i in range(32,100,16))
icon("activity","#697682","#17212f",f'''
    <rect x="15" y="15" width="98" height="98" rx="21" fill="#0f202b" stroke="#9aa9af" stroke-width="2"/>
    {grid}
    <path d="M19 75H36L45 59L56 92L69 33L80 76L87 64L92 75H109" stroke="#2bf792" stroke-width="5" fill="none"/>
''')
icon("video","#ff99b5","#f03274",'''
    <g stroke="#fff" fill="none" stroke-width="8">
    <path d="M43 25L56 39M85 25L72 39"/>
    <rect x="24" y="39" width="80" height="59" rx="14"/>
    <path d="M41 63L51 59M87 63L77 59"/>
    <path d="M55 77Q60 84 64 77Q68 84 73 77" stroke-width="5"/>
    </g>
''')
icon("remote","#a79aff","#513ae5",'''
    <rect x="20" y="27" width="88" height="63" rx="11" fill="#fff"/>
    <rect x="26" y="33" width="76" height="51" rx="6" fill="#4239c8"/>
    <path d="M34 66Q58 20 102 49V84H32Z" fill="#27bdfc"/>
    <path d="M26 44C84 89 88 32 102 41V78Q102 84 96 84H32Q26 84 26 78Z" fill="#746aff"/>
    <path d="M56 89H72V98H86Q91 98 91 104H37Q37 98 42 98H56Z" fill="url(#metal)"/>
    <path d="M73 65L105 79L92 83L103 97L96 103L84 89L79 101Z" fill="#fff" stroke="#352689" stroke-width="3"/>
''')
keys=''.join(f'<rect x="{x}" y="{y}" width="9" height="10" rx="2.3" fill="#413720"/>' for x in range(27,99,13) for y in (43,58))
icon("keyboard","#ffd76f","#ff8d00",f'''
    <rect x="17" y="36" width="94" height="63" rx="11" fill="#985419"/>
    <rect x="17" y="32" width="94" height="63" rx="11" fill="#fffdf5"/>
    {keys}
    <path d="M31 78h2M46 78H82M95 78h2" stroke="#413720" stroke-width="9"/>
''')
spokes=''.join(f'<path transform="rotate({i*15} 64 64)" d="M64 18V34" stroke="#dce3ed" stroke-width="5.2"/>' for i in range(24))
icon("settings","#e6eaf2","#828c9f",f'''
    <circle cx="64" cy="64" r="50" fill="#344055" stroke="#f6faff" stroke-width="2"/>
    {spokes}
    <circle cx="64" cy="64" r="34" stroke="url(#metal)" stroke-width="10" fill="#414959"/>
    <path d="M64 35V64L38 79M64 64L90 79" stroke="url(#metal)" stroke-width="9" fill="none"/>
    <circle cx="64" cy="64" r="19" fill="url(#metal)"/><circle cx="64" cy="64" r="11" fill="#313c51"/>
''')

symbols={
    'menu': '<path d="M3 17L9 7Q10 5 11 7L14 12L16 9Q17 7.5 18 9L23 17ZM4 20H22" />',
    'sound': '<path d="M3 9H7L12 5V19L7 15H3ZM16 9Q19 12 16 15M19 6Q25 12 19 18"/>',
    'muted': '<path d="M3 9H7L12 5V19L7 15H3ZM16 10L21 15M16 15L21 10"/>',
    'wifi': '<path d="M2 8Q12 -1 22 8M5 11Q12 5 19 11M8 14Q12 11 16 14M11.6 17.8h.8" stroke-width="2.5"/>',
    'controls': '<rect x="3" y="4" width="18" height="6" rx="3"/><rect x="3" y="14" width="18" height="6" rx="3"/><circle cx="7" cy="7" r="1.35" fill="white"/><circle cx="17" cy="17" r="1.35" fill="white"/>',
    'sun': '<circle cx="12" cy="12" r="4.5"/><path d="M12 1v3m0 16v3M1 12h3m16 0h3M4.3 4.3l2 2m11.4 11.4l2 2M4.3 19.7l2-2M17.7 6.3l2-2"/>',
    'power': '<path d="M12 2V12M7.5 5Q3 7.5 3 12A9 9 0 1 0 21 12Q21 7.5 16.5 5" />',
}
for name,paths in symbols.items():
    svg=f'<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48" viewBox="0 0 24 24"><g stroke="white" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" fill="none">{paths}</g></svg>'
    (OUT/f'{name}.png').write_bytes(resvg_py.svg_to_bytes(svg_string=svg,skip_system_fonts=True))
