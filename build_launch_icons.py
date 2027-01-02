"""Render original Dock and app icons at 192 px from SVG. Requires resvg-py."""
from pathlib import Path

import resvg_py

OUT = Path(__file__).resolve().with_name("assets")
FRAME = "M64 3 C110 3 125 9 125 64 S110 125 64 125 3 119 3 64 18 3 64 3Z"


def gradient(name, top, bottom, x2=0):
    return f"""<linearGradient id="{name}" x2="{x2}" y2="1">
        <stop stop-color="{top}"/><stop offset="1" stop-color="{bottom}"/>
    </linearGradient>"""


def icon(name, top, bottom, artwork, defs=""):
    # Match build_icons.py's light direction, two-unit foot and inset rim.
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="192" height="192" viewBox="0 0 128 128">
    <defs>
        {gradient("body", top, bottom)}
        {gradient("porcelain", "#ffffff", "#e5effe")}
        {gradient("metal", "#ffffff", "#a5b7d9")}
        <linearGradient id="rim" x2="0" y2="1">
            <stop stop-color="#fff" stop-opacity=".75"/>
            <stop offset=".5" stop-color="#fff" stop-opacity=".1"/>
            <stop offset="1" stop-color="#001028" stop-opacity=".3"/>
        </linearGradient>
        <clipPath id="frame"><path d="{FRAME}"/></clipPath>
        {defs}
    </defs>
    <path d="{FRAME}" transform="translate(0 2)" fill="#02071e" opacity=".26"/>
    <path d="{FRAME}" fill="url(#body)"/>
    <g clip-path="url(#frame)" stroke-linejoin="round" stroke-linecap="round">
        <path d="M-3 5H135V35Q82 27 44 51T-3 66Z" fill="white" opacity=".055"/>
        {artwork}
    </g>
    <path d="{FRAME}" stroke="url(#rim)" stroke-width="2.2" fill="none"/>
    </svg>"""
    (OUT / f"{name}.png").write_bytes(resvg_py.svg_to_bytes(svg_string=svg, skip_system_fonts=True))


def apps():
    colors = [
        ("#7ceaff", "#1399ff"), ("#ffc36c", "#ff7026"), ("#c9a5ff", "#7759ff"),
        ("#ff91a9", "#f62f65"), ("#adffad", "#11ca91"), ("#85bdff", "#3766ff"),
        ("#fff48b", "#ffa300"), ("#ffa5f6", "#ed48c3"), ("#70ffef", "#06aac3"),
    ]
    defs, tiles = [], []
    for i, (top, bottom) in enumerate(colors):
        defs.append(gradient(f"tile{i}", top, bottom, .35))
        x, y = 22 + (i % 3) * 30, 21 + (i // 3) * 30
        tile = "M12 0C22 0 24 2 24 12S22 24 12 24 0 22 0 12 2 0 12 0Z"
        tiles.append(f"""<g transform="translate({x} {y})">
            <path d="{tile}" transform="translate(0 2)" fill="#060a24" opacity=".65"/>
            <path d="{tile}" fill="url(#tile{i})" stroke="url(#rim)" stroke-width="1.3"/>
        </g>""")
    icon("apps", "#596783", "#1a213a", "".join(tiles), "".join(defs))


def inbox():
    icon("inbox", "#43ddc0", "#008993", """
        <path d="M20 77L31 53Q33 50 39 50H89Q95 50 97 53L108 77V95Q108 105 98 105H30Q20 105 20 95Z" fill="#005565" opacity=".5"/>
        <path d="M24 76L35 53H93L104 76L91 93H37Z" fill="#00697e" opacity=".6"/>
        <path d="M24 74L33 54Q34 52 35 52M104 74L95 54Q94 52 93 52" fill="none" stroke="#cdf9ff" stroke-width="7"/>
        <path d="M64 28V63M47 47L64 64L81 47" transform="translate(0 3)" fill="none" stroke="#00505a" opacity=".45" stroke-width="11"/>
        <path d="M64 28V63M47 47L64 64L81 47" fill="none" stroke="#fff" stroke-width="11"/>
        <path d="M20 75Q20 71 24 71H43Q47 71 49 76Q52 84 64 84T79 76Q81 71 85 71H104Q108 71 108 75V90
                 Q108 102 96 102H32Q20 102 20 90Z" fill="url(#porcelain)" stroke="#fff" stroke-width="1"/>
        <path d="M30 75H42M86 75H98" stroke="#fff" stroke-width="2"/>
    """)


def browser():
    ticks = "".join(
        f'<path transform="rotate({i * 11.25} 64 64)" d="M64 23V{32 if i % 4 == 0 else 27}" '
        f'stroke="white" stroke-opacity="{1 if i % 4 == 0 else .73}" stroke-width="{2.6 if i % 4 == 0 else 1.5}"/>'
        for i in range(32)
    )
    icon("browser", "#57deff", "#1262e1", f"""
        <circle cx="64" cy="66" r="51" fill="#0b428d" opacity=".4"/>
        <circle cx="64" cy="64" r="50" fill="url(#porcelain)"/>
        <circle cx="64" cy="64" r="45" fill="url(#sea)" stroke="#2c78c9" stroke-width="1"/>
        {ticks}
        <g transform="rotate(42 64 64)">
            <path d="M64 22L74 64L64 106L54 64Z" fill="#051d63" opacity=".48" transform="translate(2 2)"/>
            <path d="M64 21L74 64H54Z" fill="#ff3b51"/>
            <path d="M64 21V64H54Z" fill="#ff816d"/>
            <path d="M64 107L74 64H54Z" fill="#fafdff"/>
            <path d="M64 107L74 64H64Z" fill="#c9eaff"/>
        </g>
        <circle cx="64" cy="64" r="4" fill="white"/>
        <circle cx="64" cy="64" r="2" fill="#194b9b"/>
    """, gradient("sea", "#17bbfc", "#1642c3", .45))


def files():
    icon("files", "#748bff", "#4142b9", """
        <path d="M17 42Q17 32 27 32H46Q51 32 55 36L61 42H100Q111 42 111 53V96Q111 105 102 105H26Q17 105 17 96Z" fill="#182980" opacity=".55"/>
        <path d="M17 37Q17 27 27 27H46Q51 27 55 31L61 37H100Q111 37 111 48V93Q111 102 102 102H26Q17 102 17 93Z"
              fill="url(#back)" stroke="#a7eeff" stroke-width="1.2"/>
        <rect x="26" y="44" width="76" height="44" rx="5" fill="#c9e8fa" transform="rotate(-6 64 66)"/>
        <rect x="24" y="46" width="80" height="44" rx="5" fill="url(#porcelain)" transform="rotate(3 64 68)"/>
        <path d="M17 64Q16 55 25 55H103Q112 55 111 64L108 93Q107 102 98 102H30Q21 102 20 93Z" fill="#155bb1"/>
        <path d="M14 63Q13 54 22 54H106Q115 54 114 63L110 92Q109 101 100 101H28Q19 101 18 92Z"
              fill="url(#flap)" stroke="#97e5ff" stroke-width="1.3"/>
        <path d="M18 62Q18 57 24 57H103" fill="none" stroke="#d7fbff" stroke-width="1.3" opacity=".8"/>
        <path d="M75 88H96" stroke="#005ebb" stroke-width="5" opacity=".48"/>
        <path d="M75 87H96" stroke="#d5f8ff" stroke-width="4"/>
    """, gradient("back", "#68ccff", "#0760bf") + gradient("flap", "#86ecff", "#1591f1"))


def editor():
    icon("editor", "#ffd06a", "#f78627", """
        <rect x="24" y="22" width="71" height="89" rx="10" fill="#b35817" opacity=".45"/>
        <rect x="24" y="19" width="71" height="88" rx="10" fill="#e5c9af"/>
        <rect x="24" y="16" width="71" height="88" rx="10" fill="url(#porcelain)" stroke="#fff" stroke-width="1.3"/>
        <path d="M37 35H70" stroke="#3b5488" stroke-width="5"/>
        <path d="M37 49H75M37 61H65M37 73H53" stroke="#a2b4cf" stroke-width="3.5"/>
        <path d="M47 91Q59 91 65 88" fill="none" stroke="#405785" stroke-width="3"/>
        <g transform="translate(64 91) rotate(34)">
            <path d="M0 0L-10 -16V-66Q-10 -71 -5 -71H5Q10 -71 10 -66V-16Z" transform="translate(1.5 2)" fill="#60300b" opacity=".27"/>
            <path d="M0 0L-10 -17H10Z" fill="#f9cea3"/>
            <path d="M0 0L-4 -7H4Z" fill="#27304b"/>
            <path d="M-10 -60H10V-17H-10Z" fill="#2456a5"/>
            <path d="M-10 -60H0V-17H-10Z" fill="#538bf2"/>
            <path d="M-8 -60H-5V-17H-8Z" fill="#8fcaff"/>
            <rect x="-10" y="-73" width="20" height="15" rx="5" fill="#ef4264"/>
            <rect x="-10" y="-63" width="20" height="8" rx="1" fill="url(#metal)"/>
        </g>
    """)


def photos():
    flowers = [
        ("#ff9533", "#ff5715"), ("#ffe151", "#ffb809"), ("#a2e66e", "#4fc24b"),
        ("#5eeeda", "#14b3b9"), ("#56bfff", "#1573ff"), ("#a788ff", "#7052df"),
        ("#ff80ce", "#ee2e99"), ("#ff787b", "#f63545"),
    ]
    defs, petals = [], []
    for i, (outer, inner) in enumerate(flowers):
        defs.append(gradient(f"petal{i}", outer, inner))
        petals.append(f"""<g transform="rotate({i * 45} 64 64)" opacity=".9">
            <path d="M64 59C57 53 47 41 48 29C49 11 67 10 75 19C84 29 75 48 64 59Z" fill="url(#petal{i})"/>
            <path d="M64 59Q54 36 68 15C77 18 80 28 76 38Q73 49 64 59Z" fill="#fff" opacity=".14"/>
        </g>""")
    icon("photos", "#fffefa", "#e4ebf7", "".join(petals), "".join(defs))


def music():
    notes = """M42 81V41Q42 36 47 35L89 25Q95 24 95 30V83Q95 94 79 96C60 99 59 78 76 75L85 73V46L52 54V92Q52 103 36 105C17 108 16 87 33 83Z"""
    icon("music", "#ff7181", "#d70850", f"""
        <g fill="none" stroke="white" opacity=".11">
            <circle cx="37" cy="92" r="31" stroke-width="2"/>
            <circle cx="37" cy="92" r="42" stroke-width="2"/>
            <circle cx="37" cy="92" r="53" stroke-width="2"/>
        </g>
        <path d="{notes}" transform="translate(3 3)" fill="#990136" opacity=".42"/>
        <path d="{notes}" transform="translate(3 0)" fill="url(#porcelain)" stroke="#fff" stroke-width="1"/>
    """)


def movie():
    stripes = "".join(f'<path d="M{x} 0h13l-9 14h-13Z"/>' for x in (12, 34, 56, 78))
    icon("movie", "#a785ff", "#5035bd", f"""
        <rect x="19" y="52" width="90" height="56" rx="10" fill="#1c154e" opacity=".6"/>
        <rect x="19" y="48" width="90" height="56" rx="10" fill="url(#board)" stroke="#c0c7f4" stroke-width="1.3"/>
        <g transform="translate(18 49)">
            <rect width="92" height="14" rx="3" fill="#172342"/>
            <g transform="translate(92 0) scale(-1 1)" fill="url(#porcelain)">{stripes}</g>
        </g>
        <g transform="translate(18 48) rotate(-14) translate(0 -14)">
            <rect width="92" height="14" rx="3" fill="#172342"/>
            <g fill="url(#porcelain)">{stripes}</g>
        </g>
        <circle cx="24" cy="49" r="8" fill="#364467" stroke="#9098bc" stroke-width="1"/>
        <circle cx="24" cy="49" r="3" fill="url(#metal)"/>
        <path d="M55 73Q55 69 59 71L79 81Q83 83 79 85L59 96Q55 98 55 94Z" fill="white"/>
    """, gradient("board", "#414d77", "#101a39"))


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for draw in (apps, inbox, browser, files, editor, photos, music, movie):
        draw()
