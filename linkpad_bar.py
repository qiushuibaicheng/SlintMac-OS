"""Static LinkPad controls in the lower letterbox. Never render per video frame."""
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFont

from linkpad_touch import WIDTH, HEIGHT
from linkpad_layout import KEYBOARD_HEIGHT, composition_height, editor_rows, keyboard_header, two_rows


_QUALITY = {"fast": ("流畅", 1), "balanced": ("均衡", 2), "sharp": ("清晰", 3)}
_UPPER = str.maketrans("1234567890;,./", "!@#$%^&*():<>?")
_INK, _BLUE = "#f1f5fc", "#8bc6ff"
_STYLES = {
    "key": ("#2b3442", "#424b59", _INK),
    "soft": ("#202937", "#333e4d", "#dbebff"),
    "blue": ("#183658", "#2c5480", _BLUE),
    "primary": ("#1375e7", "#4696f5", "#ffffff"),
}


@lru_cache(maxsize=4)
def _font(size):
    for path, index in (("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
                        ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
                        ("C:/Windows/Fonts/msyh.ttc", 0),
                        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 0)):
        if Path(path).is_file():
            return ImageFont.truetype(path, size, index=index, layout_engine=ImageFont.Layout.BASIC)
    return ImageFont.load_default()


@lru_cache(maxsize=16)
def _cap(w, h, style):
    # Rasterize each distinct rounded edge once at 2x. Keep the full bar 1:1.
    tile = Image.new("RGBA", (w * 2, h * 2))
    fill, line, _ = _STYLES[style]
    ImageDraw.Draw(tile).rounded_rectangle((0, 0, w * 2 - 1, h * 2 - 1),
                                           max(12, h // 2), fill, line, 2)
    return tile.resize((w, h), Image.Resampling.LANCZOS)


@lru_cache(maxsize=24)
def _icon(name, size, color):
    # Draw in a 96-unit square, independent of installed symbol fonts.
    im = Image.new("RGBA", (96, 96))
    d = ImageDraw.Draw(im)

    def line(*points):
        d.line(points, color, 7, joint="curve")
        for x, y in (points[0], points[-1]):
            d.ellipse((x-3, y-3, x+3, y+3), color)

    if name == "keyboard":
        d.rounded_rectangle((5, 18, 90, 78), 11, outline=color, width=6)
        for y in (33, 47):
            for x in range(20, 80, 14):
                d.rounded_rectangle((x, y, x + 6, y + 6), 2, color)
        line((31, 65), (65, 65))
    elif name == "pad":
        d.rounded_rectangle((23, 5, 73, 90), 25, outline=color, width=7)
        line((48, 21), (48, 36))
    elif name == "direct":
        # A touch target and a stylus pointer.
        d.arc((8, 6, 67, 65), 89, 374, color, 6)
        d.ellipse((26, 24, 48, 46), color)
        d.polygon(((41, 40), (88, 59), (68, 65), (82, 81),
                   (74, 88), (60, 71), (52, 88)), color)
    elif name == "fit":
        d.rounded_rectangle((24, 31, 72, 65), 5, outline=color, width=6)
        for x, dx in ((6, 19), (90, -19)):
            for y, dy in ((13, 16), (83, -16)):
                line((x + dx, y), (x, y), (x, y + dy))
    elif name.startswith("q"):
        for i in range(3):
            x = 10 + i * 28
            d.rounded_rectangle((x, 56 - i * 22, x + 18, 82), 7,
                                color if i < int(name[-1]) else "#557291")
    elif name == "shift":
        line((32, 79), (32, 46), (13, 46), (48, 12), (83, 46),
             (64, 46), (64, 79), (32, 79))
    elif name == "backspace":
        line((35, 18), (88, 18), (88, 78), (35, 78), (6, 48), (35, 18))
        line((45, 35), (71, 61))
        line((45, 61), (71, 35))
    elif name == "enter":
        line((86, 20), (86, 58), (12, 58))
        line((35, 34), (11, 58), (35, 82))
    elif name == "globe":
        d.ellipse((7, 7, 89, 89), outline=color, width=6)
        d.ellipse((29, 7, 67, 89), outline=color, width=5)
        line((10, 48), (86, 48))
    elif name == "hide":
        d.rounded_rectangle((5, 8, 91, 63), 10, outline=color, width=6)
        for y in (22, 35):
            for x in range(20, 80, 14):
                d.rounded_rectangle((x, y, x+5, y+5), 2, color)
        line((31, 51), (65, 51))
        line((30, 75), (48, 87), (66, 75))
    elif name == "sun":
        from math import sin, cos, pi
        d.ellipse((26, 26, 70, 70), outline=color, width=7)
        for i in range(8):
            dx, dy = cos(i*pi/4), sin(i*pi/4)
            line(*[(round(48+r*dx), round(48+r*dy)) for r in (34, 43)])
    elif name == "moon":
        d.ellipse((7, 9, 86, 88), color)
        d.ellipse((33, -4, 100, 63), (0, 0, 0, 0))
        d.polygon(((68, 6), (72, 22), (88, 26), (72, 30),
                   (68, 46), (64, 30), (48, 26), (64, 22)), color)
    elif name == "swap":
        line((12, 31), (84, 31), (64, 11))
        line((84, 65), (12, 65), (32, 85))
    elif name == "back":
        line((60, 13), (25, 48), (60, 83))
    elif name in ("left", "up", "right", "down"):
        line((48, 85), (48, 13))
        line((17, 43), (48, 12), (79, 43))
        im = im.rotate({"left": 90, "up": 0, "right": -90, "down": 180}[name])
    return im.resize((size, size), Image.Resampling.LANCZOS)



# The two palettes share geometry. Only surfaces and glyph colours differ.
# A cap's stops are top, bottom, rim, shadow and legend.
_DAY = {
    "base": ("#d9e3f5", "#dedcf6", "#c4d6ec", "#c7c8e7"),
    "key": ("#ffffff", "#f4f7ff", "#ffffff", "#98a9c8", "#202b47"),
    "mod": ("#e6edfc", "#d9e3f7", "#f6faff", "#9baacc", "#35466a"),
    "tint": ("#e4e6ff", "#d8dcff", "#f6f7ff", "#a4a5d4", "#474ec2"),
    "accent": ("#7479ff", "#5355e2", "#9296ff", "#4445b9", "#ffffff"),
    "field": "#f7f9ff", "sub": "#627197", "divider": "#b4c0df", "warn": "#af5106",
}
_NIGHT = {
    "base": ("#202c49", "#2c2548", "#111c32", "#1e1d37"),
    "key": ("#465473", "#354262", "#596987", "#0b1226", "#f6f8ff"),
    "mod": ("#313f60", "#293653", "#435376", "#0a1328", "#d7e2fc"),
    "tint": ("#413f77", "#353562", "#55568a", "#12132a", "#cccaff"),
    "accent": ("#9187ff", "#645be7", "#aca2ff", "#363080", "#ffffff"),
    "field": "#141e38", "sub": "#b3c1e0", "divider": "#434b6d", "warn": "#ffc581",
}


def _wash(colors, width, height):
    strip = Image.new("RGBA", (len(colors)//2, 2))
    strip.putdata([ImageColor.getrgb(c) + (255,) for c in colors])
    return strip.resize((width, height), Image.Resampling.BILINEAR)


@lru_cache(maxsize=24)
def _surface(w, h, stops, radius=22, depth=4):
    # Only precomputed keycaps are supersampled. Keep the typing path 1:1.
    top, bottom, edge, shadow, _ = stops
    tile = Image.new("RGBA", (w*2, h*2))
    box = (0, 0, w*2-1, 2*(h-depth)-1)
    d = ImageDraw.Draw(tile)
    if depth:
        d.rounded_rectangle((0, depth*2, w*2-1, h*2-1), radius*2, shadow)
    mask = Image.new("L", tile.size)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius*2, 255)
    tile.paste(_wash((top, bottom), *tile.size), (0, 0), mask)
    d.rounded_rectangle(box, radius*2, outline=edge, width=2)
    return tile.resize((w, h), Image.Resampling.LANCZOS)


@lru_cache(maxsize=4)
def _latin(size):
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/segoeui.ttf"):
        if Path(path).is_file():
            return ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.BASIC)
    return _font(size)


class _Bar:
    def __init__(self, height):
        self.h = height
        self.buttons = []
        strip = Image.new("RGBA", (1, 2), "#111824")
        strip.putpixel((0, 1), (9, 14, 22, 255))
        self.image = strip.resize((WIDTH, height), Image.Resampling.BILINEAR)
        self.draw = ImageDraw.Draw(self.image)
        self.draw.line((0, 0, WIDTH - 1, 0), "#242d3b")

    def label(self, cx, cy, label, size, color, icon=None):
        font = _font(size)
        left, top, right, bottom = self.draw.textbbox((0, 0), label, font=font)
        width = right - left
        if icon:
            side = round(size * 1.31)
            gap = round(size * .34) if label else 0
            x = round(cx - (width + gap + side) / 2)
            self.image.alpha_composite(_icon(icon, side, color), (x, cy - side // 2))
            cx += (side + gap) / 2
        if label:
            self.draw.text((round(cx - width / 2) - left, cy - (bottom - top) // 2 - top),
                           label, font=font, fill=color)

    def key(self, x, y, w, h, label, action, size, style="key", icon=None):
        # Make visual gutters tappable up to their midpoint, while keeping
        # adjacent keys disjoint and never catching the Windows taskbar.
        dx, dy = self.padding
        dy = min(dy, y, self.h - y - h)
        self.buttons.append((x-dx, HEIGHT-self.h+y-dy, w+2*dx, h+2*dy, action))
        self.image.alpha_composite(_cap(w, h, style), (x, y))
        self.label(x + w // 2, y + h // 2, label, size, _STYLES[style][2], icon)

    def dial(self, cx, cy):
        from math import cos, sin, radians
        # The event handler derives its centre from this exact hit rectangle.
        r = min(80, cy - 5)
        self.buttons.append((cx-r, HEIGHT-self.h+cy-r, 2*r, 2*r, "dial"))
        tile = Image.new("RGBA", (320, 320))
        draw = ImageDraw.Draw(tile)
        draw.ellipse((3, 3, 316, 316), "#202e43", "#435674", 3)
        draw.ellipse((12, 12, 307, 307), "#182437", "#111c2c", 3)
        draw.ellipse((72, 72, 247, 247), "#263956", "#395475", 3)

        def polar(radius, angle):
            return round(159.5 + radius*cos(radians(angle))), round(159.5 + radius*sin(radians(angle)))

        for angle in range(0, 360, 9):
            major = angle % 45 == 0
            draw.line((polar(126 if major else 132, angle), polar(143, angle)),
                      "#93b4da" if major else "#526c8f", 4 if major else 3)
        draw.ellipse((49, 49, 270, 270), outline="#334c6a", width=4)
        # A double-ended arc around three o'clock shows both turning directions.
        draw.arc((49, 49, 270, 270), -48, 48, "#59aaff", 7)
        for direction in (-1, 1):
            draw.polygon((polar(107, 57*direction), polar(94, 45*direction),
                          polar(120, 45*direction)), "#9bd1ff")
        self.image.alpha_composite(tile.resize((2*r, 2*r), Image.Resampling.LANCZOS), (cx-r, cy-r))
        self.label(cx, cy, "滚轮", round(r*.38), "#e1efff")

    def controls(self, mode, quality, control):
        self.padding = 6, 16
        h = min(98, self.h - 16)
        y = (self.h - h) // 2 - (8 if self.h >= 144 else 0)
        size = min(33, round(h * .54))
        self.key(48, y, 220, h, "返回桌面", "exit", size, "primary", "back")
        # The local zoom reset stays in the same spot even in view-only mode.
        self.key(1209, y, 146, h, "还原", "fit", size, "blue", "fit")
        label, n = _QUALITY.get(quality, _QUALITY["balanced"])
        self.key(1401 if control and self.h >= 112 else 1810, y, 180, h, label,
                 "quality", size, "blue", f"q{n}")
        if control:
            pad = mode == "pad"
            self.key(286, y, 213, h, "触控板" if pad else "直接触控", "mode", size,
                     "blue", "pad" if pad else "direct")
            if self.h >= 112:
                self.key(1597, y, 180, h, "键盘", "keyboard", size, "soft", "keyboard")
                self.dial(1910, y + h//2)
            x = 545
            for w, name, key in ((100, "Esc", "esc"), (100, "Tab", "tab"),
                                 (95, "复制", "ctrl+c"), (95, "粘贴", "ctrl+v"),
                                 (95, "切换", "switch"), (95, "桌面", "win")):
                self.key(x, y, w, h, name, key, size, "soft")
                x += w + 14
            for x in (522, 1378):
                self.draw.line((x, y + h // 5, x, y + h * 4 // 5), "#374251", 2)
        else:
            self.label(738, y + h // 2, "仅查看  ·  电脑未授权控制", size, "#aabbcf")
        if self.h >= 144:
            self.draw.rounded_rectangle((921, self.h - 19, 1127, self.h - 12), 4, "#94a2b5")

    def symbol(self, cx, cy, text, size, color):
        # Full-width CJK punctuation often uses only one corner of its advance.
        mask, _, _, _ = _glyph(size, text)
        box = mask.getbbox()
        if box:
            mask = mask.crop(box)
            self.image.paste(ImageColor.getrgb(color),
                             (cx-mask.width//2, cy-mask.height//2,
                              cx-mask.width//2+mask.width, cy-mask.height//2+mask.height), mask)

    def tablet_keyboard(self, shift, chinese, night):
        skin = _NIGHT if night else _DAY
        self.image = _wash(skin["base"], WIDTH, self.h)
        self.draw = ImageDraw.Draw(self.image)
        top = HEIGHT - self.h
        # Idle shortcuts and the candidate strip occupy the same footprint.
        row = editor_rows(self.h, chinese)
        rail = composition_height(self.h)
        symbols = "！、：；“”（）《》…—" if chinese else "@'_+-=:\"()[]"
        for i, symbol in enumerate(symbols):
            x = 16 + i*168
            self.buttons.append((x, top+row, 168, rail, "text:" + symbol))
            self.symbol(x+84, row+rail//2, symbol, 38, skin["mod"][-1])
            if i:
                self.draw.line((x, row+24, x, row+rail-24), skin["divider"], 2)

        # Stagger the home row and lower row by moving only the edge keys.
        # The hit areas meet midway across the gutters, even on rounded corners.
        y = row + rail
        for r, pitch in enumerate((110, 134, 134, 134, 128)):
            x = 16

            def key(w, label, action, style="mod", icon=None, size=38, hint=None):
                nonlocal x
                self.buttons.append((x, top+y, w, pitch, action))
                colors = skin[style]
                self.image.alpha_composite(_surface(w-12, pitch-10, colors), (x+6, y+5))
                cx, cy = x+w//2, y+pitch//2-2
                if action.startswith("text:") and label.isascii() and label.isalnum():
                    # One baseline per row keeps the descenders of g, j, p, q, y natural.
                    baseline = cy + round(size*(.35 if shift or label.isdigit() else .27))
                    self.draw.text((cx, baseline), label, font=_latin(size),
                                   fill=colors[-1], anchor="ms")
                    if label.lower() in ("f", "j"):
                        yy = y+pitch-24
                        self.draw.rounded_rectangle((cx-15, yy, cx+15, yy+4), 2, skin["divider"])
                elif action.startswith("text:"):
                    self.symbol(cx, cy, label, size, colors[-1])
                else:
                    self.label(cx, cy, label, size, colors[-1], icon)
                if hint:
                    self.symbol(x+w-34, y+30, hint, 26, skin["sub"])
                x += w

            def chars(group):
                for c in group:
                    upper = c.upper().translate(_UPPER)
                    lower = c.translate(str.maketrans(";,./", "'，。？")) if chinese else c
                    glyph = upper if shift else lower
                    hint = (lower if shift else upper) if not c.isalpha() else None
                    key(168, glyph, "text:" + glyph, "key", size=62 if c.isalpha() else 50, hint=hint)

            if r == 0:
                key(168, "Esc", "esc")
                chars("1234567890")
                key(168, "", "backspace", icon="backspace", size=43)
            elif r == 1:
                key(168, "Tab", "tab")
                chars("qwertyuiop")
                key(168, "Del", "delete")
            elif r == 2:
                key(222, "中文" if chinese else "英文", "language", "tint", "globe")
                chars("asdfghjkl")
                key(282, "回车", "enter", "accent", "enter")
            elif r == 3:
                key(284, "Shift", "shift", "accent" if shift else "mod", "shift")
                chars("zxcvbnm,.")
                # The last key aligns the end of the row with Enter and Hide.
                c = "?" if shift else ("？" if chinese else "/")
                key(220, c, "text:" + c, "key", size=50, hint=None if chinese else ("/" if shift else "?"))
            else:
                key(224, "桌面", "exit", "mod", "back", 34)
                chars(";")
                key(740, "空格", "space", "key", size=34)
                for name in ("left", "up", "down", "right"):
                    key(164, "", name, "mod", name, 34)
                key(228, "收起", "keyboard", "tint", "hide", 34)
            assert x == WIDTH-16
            y += pitch
        assert y == self.h

    def tablet_editor(self, local, enabled, composing, night):
        skin = _NIGHT if night else _DAY
        self.image = _wash(skin["base"][:2]*2, WIDTH, self.h)
        self.draw = ImageDraw.Draw(self.image)
        cy = self.h//2 + 4

        def button(x, w, text, action, style="mod", icon=None):
            if action:
                self.buttons.append((x, HEIGHT-self.h, w, self.h, action))
            colors = skin[style]
            self.image.alpha_composite(_surface(w-12, 76, colors, 26, 2), (x+6, cy-38))
            self.label(x+w//2, cy-1, text, 32, colors[-1], icon)

        button(16, 242, "本地编辑" if local else "直接输入", "draft", "tint", "swap")
        if local:
            self.draw.rounded_rectangle((264, cy-38, 1620, cy+36), 25, skin["field"])
            if not enabled:
                self.label(504, cy-1, "在这里写好，再输入电脑", 31, skin["sub"])
            button(1626, 118, "清空", "clearDraft")
            button(1744, 188, "先选词" if composing else "输入电脑",
                   None if composing else "sendDraft", "accent" if enabled and not composing else "mod")
        else:
            self.label(1090, cy, "按键直接发送到电脑，点左侧切换为本地编辑", 30, skin["mod"][-1])
        button(1932, 100, "", "skin", "tint", "sun" if night else "moon")

    def keyboard(self, shift, chinese=False, night=False):
        if self.h == KEYBOARD_HEIGHT:
            self.tablet_keyboard(shift, chinese, night)
            return
        # Twenty units per row leave room for a real number pad at 16:9.
        self.padding = 4, 3
        strip = keyboard_header(self.h, chinese)
        pitch = min(114, (self.h - strip) // 3)
        height = pitch - 6
        size = min(38, round(height * .55))
        top = strip + (self.h - strip - 3 * pitch) // 2 + 3
        if chinese and two_rows(self.h):
            cy = strip - composition_height(self.h)//2
            self.label(172, cy, "中文拼音", 27, _BLUE)
            self.label(1040, cy, "轻点选词     ·     空格选首项     ·     回车输入字母",
                       25, "#b0bfd4")
        dark = "primary" if shift else "blue"
        rows = (
            (("返回桌面", "exit", 2, "primary"), "qwertyuiop", ("退格", "backspace", 2),
             "123", ("Esc", "esc"), ("", "up", 1, "soft", "up"), ("Del", "delete")),
            ((("中/英" if chinese else "英/中"), "language", 1.25, "primary" if chinese else "blue"),
             ("Tab", "tab"), "asdfghjkl;", ("回车", "enter", 1.75, "blue"),
             "456", ("", "left", 1, "soft", "left"), ("", "down", 1, "soft", "down"),
             ("", "right", 1, "soft", "right")),
            (("Shift", "shift", 2, dark, "shift"), "zxcvbnm,./", ("空格", "space", 2),
             "7890", ("收起", "keyboard", 2, "blue", "keyboard")),
        )
        for i, row in enumerate(rows):
            x, y = 28, top + i * pitch
            for group in row:
                if isinstance(group, tuple):
                    name, key, units, style, icon = (*group, *(1, "soft", None)[len(group)-2:])
                    width = int(units * 100)
                    self.key(x, y, width - 8, height, name, key, size, style, icon)
                    x += width
                else:
                    chars = group.upper().translate(_UPPER) if shift else group
                    if chinese:
                        chars = chars.translate(str.maketrans(";,./", "'，。？"))
                    for char in chars:
                        self.key(x, y, 92, height, char, "text:" + char,
                                 min(46, round(height * .56)))
                        x += 100


def render_editor(h, local, enabled, composing, night=False):
    # Only the static chrome is shared between drafts.
    b = _Bar(h)
    if h == editor_rows(KEYBOARD_HEIGHT, True):
        b.tablet_editor(local, enabled, composing, night)
        return b.image.tobytes(), tuple(b.buttons)
    b.padding = 4, 3
    size = min(33 if h >= 76 else 29, h//2)
    pad = max(4, (h-92)//2)
    b.key(28, pad, 220, h-2*pad, "本地编辑" if local else "直接输入", "draft",
          size, "blue" if local else "soft", "swap")
    if local:
        b.draw.rounded_rectangle((264, pad, 1620, h-pad-1), min(18, h//4),
                                 "#0b1421", "#3d526b", 2)
        if not enabled:
            b.label(940, h//2, "先在这里写好，再点「输入电脑」", size, "#9dadc1")
        b.key(1636, pad, 130, h-2*pad, "清空", "clearDraft", size, "soft")
        b.key(1782, pad, 238, h-2*pad, "请先选词" if composing else "输入电脑",
              "sendDraft", size, "primary" if enabled and not composing else "soft")
        if composing:
            b.buttons.pop()
    else:
        b.label(1100, h//2, "按键直接发给电脑     ·     轻点左侧切换到本地编辑",
                size, "#b0bfd4")
    return b.image.tobytes(), tuple(b.buttons)


def editor_strip(height, chinese, local, draft, composing=False, night=False):
    """Paint the visible input around the caret. Cached images contain no text."""
    from linkpad_draft import units
    from linkpad_layout import load_editor
    h = editor_rows(height, chinese)
    base, buttons = load_editor(h, local, bool(local and draft.text), local and composing, night)
    if not local or not draft.text:
        return base, buttons
    skin = _NIGHT if night or height != KEYBOARD_HEIGHT else _DAY
    ink = ImageColor.getrgb(skin["key"][-1])
    im = Image.frombytes("RGBA", (WIDTH, h), base)
    d = ImageDraw.Draw(im)
    size = min(34, h//2)
    if draft.text:
        # Bound glyph work to the viewport even for 512 narrow characters.
        shown = draft.text.replace("\n", "↵").replace("\t", "→")
        pos = draft.caret
        left = max(0, pos-96)
        start = left
        width = 0
        for j in range(pos-1, left-1, -1):
            step = _glyph(size, shown[j])[3]
            if width+step > (1100 if pos == len(shown) else 820):
                start = j+1
                break
            width += step
        x = 292
        if start:
            _strip_text(im, x+12, h//2, "…", size, _BLUE)
            x += 40
        caret = x+width
        for j in range(start, min(len(shown), pos+96)):
            mask, dx, dy, step = _glyph(size, shown[j])
            if x+step > 1416:
                _strip_text(im, x+14, h//2, "…", size, _BLUE)
                break
            y = h//2 + round(size*.37) + dy
            im.paste(ink, (x+dx, y, x+dx+mask.width, y+mask.height), mask)
            x += step
        d.line((caret, h//5, caret, h-h//5), skin["tint"][-1], 3)
    count = units(draft.text)
    _strip_text(im, 1540, h//2, "已达上限" if draft.full else f"{count}/512",
                min(23, h//2), skin["warn"] if draft.full or count == 512 else skin["sub"])
    return im.tobytes(), buttons


def warm_editor():
    # Only fixed font resources. Never render or cache a user's drafts here.
    for c in "0123456789/":
        _glyph(23, c)
    _glyph(34, "中")
    _strip_background(composition_height(KEYBOARD_HEIGHT))


@lru_cache(maxsize=2)
def _strip_background(h, night=False):
    bar = _Bar(h)
    skin = _NIGHT if night or h != composition_height(KEYBOARD_HEIGHT) else _DAY
    if h == composition_height(KEYBOARD_HEIGHT):
        bar.image = _wash(skin["base"][:2]*2, WIDTH, h)
        bar.draw = ImageDraw.Draw(bar.image)
    bar.label(400, h//2, "×", min(38, h//2), skin["sub"])
    return bar.image


@lru_cache(maxsize=320)
def _glyph(size, char):
    # A word and its homophones share most glyphs. Cache only individual
    # grayscale masks in this session, never words, preedit strings or lines.
    font = _font(size)
    mask, (x, y) = font.getmask2(char, mode="L", anchor="ls")
    return Image.frombytes("L", mask.size, bytes(mask)), x, y, round(font.getlength(char))


def _strip_text(image, cx, cy, text, size, color, max_width=None):
    glyphs = [_glyph(size, c) for c in text]
    width = sum(g[3] for g in glyphs)
    if max_width and width > max_width:
        ellipsis = _glyph(size, "…")
        width += ellipsis[3]
        while glyphs and width > max_width:
            width -= glyphs.pop(0)[3]
        glyphs.insert(0, ellipsis)
    ink = ImageColor.getrgb(color)
    cursor = cx - width//2
    baseline = cy - (min(g[2] for g in glyphs) + max(g[2]+g[0].height for g in glyphs))//2
    for mask, x, y, advance in glyphs:
        image.paste(ink, (cursor+x, baseline+y, cursor+x+mask.width, baseline+y+mask.height), mask)
        cursor += advance


def candidate_strip(height, generation, raw, words, page, night=False):
    """Render only the live strip. None of this text enters the layout cache."""
    h = composition_height(height)
    skin = _NIGHT if night or height != KEYBOARD_HEIGHT else _DAY
    image = _strip_background(h, night).copy()
    draw = ImageDraw.Draw(image)
    buttons = []
    cy = h // 2
    size = min(38, h // 2)
    def button(x, w, choice):
        buttons.append((x, HEIGHT - height, w, h, f"ime:{generation}:{choice}"))

    # Let long phrases use fewer, wider cells. Never truncate a selectable word.
    length = max(map(len, words), default=1)
    count = max(1, min(6, 1320 // (length * size + 42)))
    start = page * count
    visible = words[start:start + count]
    _strip_text(image, 186, cy, raw, min(31, size), skin["tint"][-1], 300)
    button(344, 112, "clear")
    if not words:
        _strip_text(image, 1080, cy, "继续输入拼音，或按回车输入字母", min(28, size), skin["sub"])
    for i, word in enumerate(visible):
        w = 1320 // count
        x = 464 + i * w
        if i == 0:
            draw.rounded_rectangle((x+4, 5, x+w-4, h-6), min(20, h//4), skin["accent"][1])
        else:
            draw.line((x, h//4, x, 3*h//4), skin["divider"], 2)
        _strip_text(image, x+w//2, cy, word, size, "#ffffff" if i == 0 else skin["key"][-1])
        button(x, w, str(start+i))
    for x, name, enabled in ((1792, "left", page > 0), (1908, "right", start+count < len(words))):
        side = min(36, size)
        image.alpha_composite(_icon(name, side, skin["tint"][-1] if enabled else skin["divider"]),
                              (x+58-side//2, cy-side//2))
        if enabled:
            button(x, 116, name)
    return image.tobytes(), tuple(buttons), start


@lru_cache(maxsize=3)
def warning_strip(reason):
    # Only local, fixed labels. Never paint received text, keys or window names.
    label = {"blocked": "操作未生效   ·   请点选电脑上的输入框，检查窗口权限",
             "offline": "连接不稳定   ·   操作已暂停，恢复后请重试",
             "dictionary": "拼音词库不可用，已切换到英文"}[reason]
    strip = _Bar(44)
    strip.label(WIDTH // 2, 21, label, 29, "#ffc581")
    return strip.image.tobytes()


@lru_cache(maxsize=3)
def _keyboard(height, shift, chinese, night):
    # The layouts are fixed. Never cache any typed input or desktop pixels.
    bar = _Bar(height)
    bar.keyboard(shift, chinese, night)
    return bar.image.tobytes(), tuple(bar.buttons)


def render_bar(height, mode, quality, keyboard=False, control=True, shift=False, chinese=False, night=False):
    """Return tightly packed RGBA bytes and full-screen LinkTouch hit regions."""
    if type(height) is not int or not 0 <= height <= HEIGHT:
        raise ValueError("invalid bottom letterbox height")
    if height < 64:
        return b"\x09\x0e\x16\xff" * (WIDTH * height), []
    if keyboard and control and height >= 144:
        data, buttons = _keyboard(height, shift, chinese and not shift, night)
        return data, list(buttons)
    bar = _Bar(height)
    bar.controls(mode, quality, control)
    return bar.image.tobytes(), bar.buttons
