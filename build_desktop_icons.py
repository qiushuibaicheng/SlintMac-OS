"""Original SlintMac Dock artwork. Build off-device with resvg-py and Pillow.

    python build_desktop_icons.py --out <staging-directory> --sheet
    python build_desktop_icons.py --out assets

Uses no fonts, external images or embedded bitmaps. The clock uses a pre-rendered texture while tracking the finger.
"""
import argparse
from io import BytesIO
from math import cos, sin, tau
from pathlib import Path

from PIL import Image
import resvg_py

SIZE = 224
FRAME = "M43 5H85C99 5 107 6 114 13S123 29 123 43V85C123 99 122 107 115 114S99 123 85 123H43C29 123 21 122 14 115S5 99 5 85V43C5 29 6 21 13 14S29 5 43 5Z"


def grad(name, *stops, diag=0):
    colors = []
    for index, stop in enumerate(stops):
        color, _, alpha = stop.partition("/")
        colors.append(f'<stop offset="{index/(len(stops)-1):.4f}" stop-color="#{color}" stop-opacity="{alpha or 1}"/>')
    return f'<linearGradient id="{name}" x2="{diag}" y2="1">{"".join(colors)}</linearGradient>'


def glow(name, color, x, y, r):
    return f'''<radialGradient id="{name}" gradientUnits="userSpaceOnUse" cx="{x}" cy="{y}" r="{r}">
        <stop stop-color="#{color}"/><stop offset="1" stop-color="#{color}" stop-opacity="0"/>
        </radialGradient>'''


def texture(palette, art, defs=""):
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{SIZE}" height="{SIZE}" viewBox="0 0 128 128">
    <defs>
    {grad("base", *palette)}
    {grad("edge", "ffffff/.84", "ffffff/.25", "152242/.04", "080e21/.45")}
    {grad("polish", "ffffff/.27", "ffffff/.02", "ffffff/0")}
    {grad("shell", "ffffff", "fbfdff", "e5edfc")}
    {grad("steel", "ffffff", "d0d9e6", "f3f6fc", "b0bbce", diag=.46)}
    <clipPath id="tile"><path d="{FRAME}"/></clipPath>{defs}
    </defs>
    <path d="{FRAME}" fill="#11142b" opacity=".1" transform="translate(0 2)" stroke="#091021" stroke-width="3"/>
    <path d="{FRAME}" fill="#050927" opacity=".22" transform="translate(0 1.8)" stroke="#08101b" stroke-width="1.3"/>
    <path d="{FRAME}" fill="url(#base)"/>
    <g clip-path="url(#tile)" stroke-linecap="round" stroke-linejoin="round">
    <path d="M0 0H128V116H0Z" fill="url(#polish)"/>
    {art}
    <path d="{FRAME}" fill="none" stroke="url(#edge)" stroke-width="3.1"/>
    <path d="{FRAME}" fill="none" stroke="#ffffff" stroke-opacity=".12" stroke-width="1"/>
    </g></svg>'''


def home():
    defs = (glow("haze", "ffddb3", 84, 55, 51)
            + grad("water", "73cfff", "2693e9", "0957c9")
            + grad("foreground", "0c6c96", "004c8d", "0c2f74")
            + grad("slopes", "54c9ac", "05a59e", "006395", diag=.3)
            + grad("sky", "307bee", "64c4ff", "ffbab0", "ff9962"))
    return texture(("1481f7", "0d46bc"), '''
    <path d="M0 0H128V77H0Z" fill="url(#sky)"/>
    <circle cx="84" cy="55" r="51" fill="url(#haze)"/>
    <circle cx="85" cy="43" r="16.5" fill="#fff8d2"/>
    <path d="M47 62L69 54L78 56L108 43L128 45V73H52Z" fill="#a779ac"/>
    <path d="M85 64C97 62 103 51 115 50L130 44V73H85Z" fill="#5959ad"/>
    <path d="M-2 65H130V128H-2Z" fill="url(#water)"/>
    <path d="M59 65H110L86 68H95L71 71H83L63 74L54 72Z" fill="#fff0bc" opacity=".81"/>
    <path d="M0 40L14 36L38 22L50 34L59 37L73 53L94 65H0Z" fill="#305bc4"/>
    <path d="M15 46L38 22L50 34L59 37L73 53L94 65H81L60 55L48 39L40 40L38 31Z" fill="#7ab4ff"/>
    <path d="M20 33L38 22L50 34L59 37L67 47L54 39L49 38L38 29L36 36L32 32L24 39L27 33Z" fill="#e4f4ff"/>
    <path d="M-4 36C32 44 44 51 56 61C69 72 52 77 24 82H-4Z" fill="#1367b2"/>
    <path d="M0 46Q70 70 46 78T42 101L0 128Z" fill="url(#slopes)"/>
    <path d="M0 84Q50 61 77 84C105 104 119 89 130 87V130H0Z" fill="#c1f5ff" opacity=".85"/>
    <path d="M0 85Q47 63 76 86C106 110 121 88 130 89V130H0Z" fill="#055dbd"/>
    <path d="M134 52C96 57 105 68 85 72S59 77 95 84C115 88 112 94 83 100L73 130H130Z" fill="#b1f3ec"/>
    <path d="M135 54C97 57 106 69 86 73S63 77 98 84C122 89 109 96 85 101L74 130H130Z" fill="url(#slopes)"/>
    <path d="M-2 66C39 74 17 91 68 98S88 121 81 132H-2Z" fill="url(#foreground)"/>
    <path d="M129 77Q120 93 86 102T38 129H130Z" fill="#133884"/>
    ''', defs)


def apps():
    palette = ("69d9ff 006bef", "ff8d7d f21053", "f2a7ff 763ae8",
               "9bf579 09b95d", "ffda56 ff7512", "75f2ed 00a7ce",
               "ffb6e8 ed328a", "a2baff 4142d7", "ffed97 ffaf00")
    defs = grad("frame", "627285", "c2cfdb", "ffffff")
    tiles = ""
    for i, pair in enumerate(palette):
        x, y = 21.5 + (i % 3) * 30, 21 + (i // 3) * 30
        defs += grad(f"t{i}", *pair.split(), diag=.24)
        tiles += f'''<g transform="translate({x} {y})">
        <rect y="1" width="25" height="25" rx="7" fill="#3e4660" stroke="url(#frame)" stroke-width="2.5" opacity=".68"/>
        <rect width="25" height="25" rx="7" fill="url(#t{i})" stroke="url(#edge)" stroke-width=".9"/>
        <path d="M2.5 14V8Q2.5 2 8 2H17Q22 2 23 7Q12 7 2.5 14" fill="url(#polish)"/>
        </g>'''
    return texture(("f7f9ff", "d9e1ee", "aebbd0"), tiles, defs)


def video():
    defs = grad("screen", "dd165c", "fc5084", "ff80ae") + glow("candy", "ffa1c7", 38, 18, 83)
    return texture(("ff6da4", "ff417b", "dd104e"), '''
    <circle cx="38" cy="18" r="83" fill="url(#candy)"/>
    <path d="M41 23L57 40M87 23L71 40" stroke="#d91c5b" stroke-width="9" transform="translate(0 2)"/>
    <path d="M41 23L57 40M87 23L71 40" stroke="#fff" stroke-width="8"/>
    <path d="M39 96V102 M89 96V102" stroke="#a61247" stroke-width="12" opacity=".48"/>
    <path d="M39 95V100 M89 95V100" stroke="#f7dded" stroke-width="11"/>
    <rect x="17" y="38" width="94" height="65" rx="18" fill="#a60d4e" opacity=".48"/>
    <rect x="17" y="35" width="94" height="65" rx="18" fill="#f2c0d8"/>
    <rect x="17" y="33" width="94" height="65" rx="18" fill="url(#shell)" stroke="#ffffff" stroke-width=".9"/>
    <rect x="26" y="42" width="76" height="47" rx="11" fill="url(#screen)" stroke="#ffffff" stroke-width="1.4"/>
    <path d="M28 64V54Q28 44 38 44H90Q96 44 99 49Q67 45 28 64" fill="url(#polish)"/>
    <path d="M39 61L51 56M77 56L89 61" stroke="#fff" stroke-width="7"/>
    <path d="M53 72C54 79 62 79 64 72C66 79 74 79 75 72" fill="none" stroke="#fff" stroke-width="4.6"/>
    ''', defs)


def douyin():
    note = ("M64 23H80C81 36 88 45 102 46V61C93 61 86 58 80 53V80"
            "C80 97 68 107 52 107C36 107 25 96 25 81C25 65 37 53 55 54V70"
            "C46 69 41 74 41 81C41 88 46 92 52 92C59 92 64 86 64 79Z")
    defs = glow("cyan", "0d7f98", 14, 37, 78) + glow("ruby", "8b0c46", 121, 101, 76)
    return texture(("252535", "0c0c19", "080712"), f'''
    <circle cx="14" cy="37" r="78" fill="url(#cyan)" opacity=".45"/>
    <circle cx="121" cy="101" r="76" fill="url(#ruby)" opacity=".46"/>
    <path d="{note}" fill="#01f3f3" transform="translate(-4.4 -4)"/>
    <path d="{note}" fill="#ff164f" transform="translate(4.4 4)"/>
    <path d="{note}" fill="url(#shell)" stroke="url(#edge)" stroke-width=".65"/>
    ''', defs)


def inbox():
    defs = (grad("inside", "003956", "009d9d") + grad("tray", "fcffff", "c6f0fb", "7dcbdc")
            + grad("arrow", "ffffff", "ffffff", "d5feff"))
    arrow = "M64 25V66 M46 49L64 67L82 49"
    lip = "M16 78Q16 72 22 72H39Q44 72 46 78Q49 85 56 85H72Q80 85 82 78Q84 72 89 72H106Q112 72 112 78V93Q112 104 102 104H26Q16 104 16 93Z"
    return texture(("56f2cc", "09c7b7", "008493"), f'''
    <path d="M16 79L29 48Q31 43 38 43H90Q97 43 99 48L112 79V99Q112 108 102 108H26Q16 108 16 99Z" fill="#00606d" opacity=".6"/>
    <path d="M16 75L29 46Q31 41 38 41H90Q97 41 99 46L112 75V92H16Z" fill="url(#tray)"/>
    <path d="M23 73L34 51Q35 47 40 47H88Q93 47 94 51L105 73V91H23Z" fill="url(#inside)"/>
    <path d="M16 78L29 46Q31 41 38 41H90Q97 41 99 46L112 78" fill="none" stroke="#fff" stroke-width="1.5"/>
    <path d="{arrow}" stroke="#00576f" stroke-width="14" opacity=".4" fill="none" transform="translate(0 3)"/>
    <path d="{arrow}" stroke="#7ed4db" stroke-width="12" fill="none" transform="translate(0 1.6)"/>
    <path d="{arrow}" stroke="url(#arrow)" stroke-width="12" fill="none"/>
    <path d="{lip}" fill="#006478" opacity=".46" transform="translate(0 2)"/>
    <path d="{lip}" fill="url(#tray)" stroke="#eaffff" stroke-width="1.1"/>
    <path d="M23 77H38M90 77H105" stroke="#fff" stroke-width="2"/>
    ''', defs)


def keyboard():
    defs = (grad("keys", "485062", "121623") + grad("case", "fffdf7", "f7f6f3", "c5c9d4")
            + grad("blue", "6ebcff", "1a59ff"))
    keys = ""
    for row, widths in enumerate(([11] * 7, [11] * 7, [11] * 7, [11, 11, 37, 11, 11])):
        x, y = 19.5, 37 + row*14
        for col, w in enumerate(widths):
            colour = "blue" if row == 3 and col == 4 else "keys"
            keys += f'''<rect x="{x}" y="{y+1.6}" width="{w}" height="11" rx="2.8" fill="#84899a"/>
            <rect x="{x}" y="{y}" width="{w}" height="11" rx="2.8" fill="url(#{colour})" stroke="#101729" stroke-width=".48"/>
            <path d="M{x+2.5} {y+1.2}h{w-5}" stroke="#fff" opacity=".25" stroke-width=".8"/>'''
            x += w + 2
    return texture(("ffdf70", "ffae25", "ff7620"), f'''
    <rect x="13" y="36" width="102" height="66" rx="13" fill="#b43c00" opacity=".4"/>
    <rect x="13" y="33" width="102" height="66" rx="12" fill="#8b8c98"/>
    <rect x="13" y="30" width="102" height="66" rx="12" fill="url(#case)" stroke="#fff" stroke-width="1.25"/>
    {keys}
    <path d="M101 84H106V82M102 82L100 84L102 86" stroke="#fff" fill="none" stroke-width="1.1"/>
    ''', defs)


def activity():
    defs = (grad("display", "102b37", "06151e", "0b1724")
            + grad("fill", "00fa9b/.66", "31ffb2/.08", "31ffb2/0")
            + grad("pulse", "d2ff9d", "21ff88", "00f2b2"))
    grid = "".join(f'<path d="M{v} 22V106 M22 {v}H106" stroke="#3f98a7" stroke-width=".64" opacity=".44"/>'
                   for v in range(28, 101, 12))
    wave = "M17 71H30L37 58L46 82L58 30L70 94L80 51L88 71H98L102 64L106 71H111"
    return texture(("bac5d0", "778592", "424959"), f'''
    <rect x="11" y="12" width="106" height="106" rx="26" stroke="url(#steel)" stroke-width="2.3" fill="#090d1a"/>
    <rect x="14" y="15" width="100" height="100" rx="23" stroke="#40445c" stroke-width="1" fill="url(#display)"/>
    {grid}
    <path d="{wave}V101H17Z" fill="url(#fill)"/>
    <path d="{wave}" stroke="#20fb91" opacity=".14" stroke-width="10" fill="none"/>
    <path d="{wave}" stroke="url(#pulse)" stroke-width="4.4" fill="none"/>
    <path d="M16 54V35Q19 16 38 16H91Q102 16 108 26Q56 28 16 54" fill="url(#polish)" opacity=".5"/>
    ''', defs)


def settings():
    defs = (grad("teeth", "ffffff", "ced5df", "818d9f", "bcc4d0", diag=.2)
            + grad("well", "21293b", "616979") + grad("core", "0b1426", "46546a"))
    teeth = []
    for i in range(16):
        for n, r in ((-.50, 35.5), (-.29, 36), (-.19, 45), (.19, 45), (.29, 36)):
            a = tau * (i + n) / 16
            teeth.append(f"{64+r*sin(a):.3f} {64-r*cos(a):.3f}")
    gear = "M" + "L".join(teeth) + "Z"
    spokes = "".join(f'''<g transform="rotate({i*60} 64 64)">
    <path d="M59 35H69L68 53H60Z" fill="url(#steel)" stroke="#808fa3" stroke-width=".55"/>
    <path d="M60 37L61 52" stroke="#fff" stroke-width="1.2"/></g>''' for i in range(6))
    return texture(("f6f7fa", "c6cfdc", "828c9f"), f'''
    <circle cx="64" cy="64" r="51" fill="url(#well)" stroke="url(#frame)" stroke-width="2.4"/>
    <path d="{gear}" fill="#101728" stroke="#1e283b" stroke-width="3" transform="translate(0 2.5)"/>
    <path d="{gear}" fill="url(#teeth)" stroke="url(#steel)" stroke-width="1.65"/>
    <circle cx="64" cy="64" r="32" stroke="url(#steel)" stroke-width="4" fill="#78869a"/>
    <circle cx="64" cy="64" r="29" fill="url(#core)"/>
    {spokes}
    <circle cx="64" cy="64" r="15" fill="url(#teeth)" stroke="url(#steel)" stroke-width="2"/>
    <circle cx="64" cy="64" r="8.5" fill="url(#core)" stroke="url(#frame)" stroke-width="1.8"/>
    ''', defs + grad("frame", "707f96", "ffffff"))


def focus():
    ticks = "".join(f'''<path transform="rotate({i*6} 64 64)" d="M64 21V{28 if i%5==0 else 23.5}"
        stroke="#{'212737' if i%5==0 else '798290'}" stroke-width="{2.6 if i%5==0 else .95}"/>''' for i in range(60))
    return texture(("ff8865", "ff483f", "df2036"), f'''
    <circle cx="64" cy="67" r="50" fill="#991536" opacity=".6"/>
    <circle cx="64" cy="64" r="50" fill="url(#steel)" stroke="#ffe8e4" stroke-width="1"/>
    <circle cx="64" cy="64" r="46" fill="url(#face)" stroke="#a9afbd" stroke-width=".9"/>
    {ticks}
    <path d="M44 52L64 64L86 39" fill="none" stroke="#647392" stroke-width="6.5" opacity=".25" transform="translate(0 2)"/>
    <path d="M44 52L64 64L86 39" fill="none" stroke="#192238" stroke-width="6.3"/>
    <path d="M59 53L80 100" stroke="#fb3e29" stroke-width="2"/>
    <circle cx="64" cy="64" r="4.1" fill="#f34032"/><circle cx="64" cy="64" r="1.7" fill="white"/>
    ''', grad("face", "e5ecf5", "ffffff", "fffafa"))


def render(svg):
    data = resvg_py.svg_to_bytes(svg_string=svg, zoom=3, skip_system_fonts=True)
    return Image.open(BytesIO(data)).convert("RGBA").resize((SIZE, SIZE), Image.Resampling.LANCZOS)


def build(out, sheet):
    out.mkdir(exist_ok=True, parents=True)
    board = Image.new("RGB", (800, 892), "#293146") if sheet else None
    for i, draw in enumerate((home, apps, video, douyin, inbox, keyboard, activity, settings, focus)):
        svg = draw()
        image = render(svg)
        if draw is focus:
            (out / "focus.svg").write_text(svg, encoding="utf-8")
        image.save(out / (draw.__name__ + ".png"))
        if board:
            board.paste(image, (32 + i % 3 * 256, 20 + i // 3 * 256), image)
            thumb = image.resize((76, 76), Image.Resampling.LANCZOS)
            board.paste(thumb, (26 + i * 84, 794), thumb)
    if board:
        board.save(out / "contact.png")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--sheet", action="store_true")
    args = parser.parse_args()
    build(args.out, args.sheet)
