"""Render five plain-text lyric masks on the listening worker, never the UI thread.

The result is tightly packed A8, top row first. Only the library bindings
are cached. Each job owns its font, layout, Cairo context and pixel buffer.
"""
from contextlib import ExitStack
import ctypes as c
from functools import lru_cache
from struct import Struct
import unicodedata


WIDTH, HEIGHT, COUNT = 736, 128, 5
_SIZE = WIDTH * HEIGHT * COUNT
_RECORD = Struct("<IIHHHH")
_SLOTS = 64
_EMPTY = bytes(_SLOTS * _RECORD.size)
_SCALE = 1024  # PANGO_SCALE
_A8, _GRAY = 2, 2  # CAIRO_FORMAT_A8, CAIRO_ANTIALIAS_GRAY
_WORD_CHAR, _END = 2, 3  # PANGO_WRAP_WORD_CHAR, PANGO_ELLIPSIZE_END


class _Rect(c.Structure):
    _fields_ = [(name, c.c_int) for name in ("x", "y", "width", "height")]


@lru_cache(maxsize=1)
def _libraries():
    # Bind full pointer signatures on 64-bit ARM. Use the installed SONAMEs
    # directly: ctypes.util.find_library may invoke a compiler or ldconfig.
    ptr, integer, real = c.c_void_p, c.c_int, c.c_double

    def bind(lib, name, result, *args):
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = args, result

    try:
        cr = c.CDLL("libcairo.so.2")
        pa = c.CDLL("libpango-1.0.so.0")
        pc = c.CDLL("libpangocairo-1.0.so.0")
        go = c.CDLL("libgobject-2.0.so.0")
        bind(cr, "cairo_image_surface_create_for_data", ptr, ptr, integer, integer, integer, integer)
        bind(cr, "cairo_surface_status", integer, ptr)
        bind(cr, "cairo_surface_flush", None, ptr)
        bind(cr, "cairo_surface_destroy", None, ptr)
        bind(cr, "cairo_create", ptr, ptr)
        bind(cr, "cairo_status", integer, ptr)
        bind(cr, "cairo_destroy", None, ptr)
        bind(cr, "cairo_font_options_create", ptr)
        bind(cr, "cairo_font_options_set_antialias", None, ptr, integer)
        bind(cr, "cairo_set_font_options", None, ptr, ptr)
        bind(cr, "cairo_font_options_destroy", None, ptr)
        bind(cr, "cairo_save", None, ptr)
        bind(cr, "cairo_restore", None, ptr)
        bind(cr, "cairo_rectangle", None, ptr, real, real, real, real)
        bind(cr, "cairo_clip", None, ptr)
        bind(cr, "cairo_move_to", None, ptr, real, real)
        bind(pc, "pango_cairo_create_layout", ptr, ptr)
        bind(pc, "pango_cairo_show_layout", None, ptr, ptr)
        bind(go, "g_object_unref", None, ptr)
        bind(pa, "pango_font_description_new", ptr)
        bind(pa, "pango_font_description_free", None, ptr)
        bind(pa, "pango_font_description_set_family", None, ptr, c.c_char_p)
        bind(pa, "pango_font_description_set_weight", None, ptr, integer)
        bind(pa, "pango_font_description_set_absolute_size", None, ptr, real)
        bind(pa, "pango_layout_set_font_description", None, ptr, ptr)
        for prop in ("auto_dir", "width", "height", "wrap", "ellipsize", "spacing"):
            bind(pa, "pango_layout_set_" + prop, None, ptr, integer)
        bind(pa, "pango_layout_set_text", None, ptr, c.c_char_p, integer)
        bind(pa, "pango_layout_get_pixel_extents", None, ptr, c.POINTER(_Rect), c.POINTER(_Rect))
        bind(pa, "pango_layout_is_ellipsized", integer, ptr)
        bind(pa, "pango_layout_index_to_pos", None, ptr, integer, c.POINTER(_Rect))
        bind(pa, "pango_layout_get_iter", ptr, ptr)
        bind(pa, "pango_layout_iter_get_index", integer, ptr)
        bind(pa, "pango_layout_iter_get_line_extents", None, ptr, c.POINTER(_Rect), c.POINTER(_Rect))
        bind(pa, "pango_layout_iter_next_line", integer, ptr)
        bind(pa, "pango_layout_iter_free", None, ptr)
    except (OSError, AttributeError) as exc:
        raise RuntimeError("Pango/Cairo text rendering unavailable") from exc
    return cr, pa, pc, go


def _text(line):
    if not isinstance(line, str) or "\x00" in line:
        raise ValueError("invalid lyric text")
    # Pango's negative height limit applies per paragraph. Flatten separators
    # before layout and cap shaping work even for pathological combining runs.
    line = " ".join(line[:512].split())
    return line.encode("utf-8")


def render(lines):
    """Return five 736 x 128 masks, or raise ValueError / RuntimeError for fallback."""
    return _render(lines, None)


def render_motion(lines, start_ms, end_ms, marks=()):
    """Append 64 little-endian <IIHHHH> entries for the active (third) mask.

    Times are absolute song milliseconds. Marks index Unicode codepoints of
    normalized text. Pixel ranges are half open and relative to this mask.
    A zero end time terminates the list unless all 64 entries are occupied.
    """
    return _render(lines, (start_ms, end_ms, marks))


def _positions(pa, layout, text, x, y, pixels):
    # Hidden characters map into the ellipsis, and RTL rectangles have
    # negative advances. Keep the normal static mask in either case.
    if pa.pango_layout_is_ellipsized(layout):
        return ()
    rows = []
    iterator = pa.pango_layout_get_iter(layout)
    if not iterator:
        return ()
    rect = _Rect()
    try:
        while True:
            pa.pango_layout_iter_get_line_extents(iterator, c.byref(rect), None)
            y0 = max(0, y + rect.y // _SCALE)
            y1 = min(HEIGHT, y + (rect.y + rect.height + _SCALE - 1) // _SCALE)
            rows.append((pa.pango_layout_iter_get_index(iterator), y0, y1))
            if not pa.pango_layout_iter_next_line(iterator):
                break
    finally:
        pa.pango_layout_iter_free(iterator)

    # Pango's ink rectangle can include empty scanlines after hinting.
    # Split in the gap between wrapped rows, then use the painted A8 bounds.
    blank = bytes(WIDTH)
    bottom = 0
    for j, (start, _, last) in enumerate(rows):
        top = bottom
        bottom = HEIGHT if j+1 == len(rows) else min(HEIGHT, max(top, (last + rows[j+1][1]) // 2))
        first, end = top, bottom
        while first < end and pixels[first*WIDTH:(first+1)*WIDTH] == blank:
            first += 1
        while end > first and pixels[(end-1)*WIDTH:end*WIDTH] == blank:
            end -= 1
        rows[j] = start, first, end

    glyphs = []
    offset = row = 0
    for i, char in enumerate(text):
        index = offset
        offset += len(char.encode("utf-8"))
        if char.isspace() or unicodedata.category(char) in ("Cf", "Mn", "Me"):
            continue
        if unicodedata.bidirectional(char) in ("R", "AL", "AN"):
            return ()
        while row + 1 < len(rows) and index >= rows[row + 1][0]:
            row += 1
        _, y0, y1 = rows[row]
        pa.pango_layout_index_to_pos(layout, index, c.byref(rect))
        if rect.width < 0:
            return ()
        x0 = max(0, x + (rect.x + _SCALE // 2) // _SCALE)
        x1 = min(WIDTH, x + (rect.x + rect.width + _SCALE // 2) // _SCALE)
        if x0 >= x1 or y0 >= y1:
            continue
        if glyphs and glyphs[-1][1:] == (x0, x1, y0, y1):
            continue  # multiple codepoints can share a single shaped cluster
        glyphs.append((i, x0, x1, y0, y1))
        if len(glyphs) > _SLOTS:
            return ()
    return glyphs


def _timing(text, glyphs, start, end, marks):
    if not glyphs or type(start) is not int or type(end) is not int or not 0 <= start < end <= 0xffffffff:
        return _EMPTY
    # Interpolate only inside a marked interval. If the next line follows
    # an instrumental break, don't stretch guessed syllables across it.
    anchors = {0: start}
    if isinstance(marks, (tuple, list)):
        for mark in marks[:len(text)+1]:
            if not isinstance(mark, (tuple, list)) or len(mark) != 2:
                continue
            i, at = mark
            if (type(i) is int and type(at) is int and
                    0 <= i <= len(text) and start <= at <= end):
                anchors[i] = at
    explicit_end = len(text) in anchors
    anchors.setdefault(len(text), end)
    points = sorted(anchors.items())
    if any(b[1] <= a[1] for a, b in zip(points, points[1:])):
        points = [(0, start), (len(text), end)]
        explicit_end = False
    data = bytearray(_EMPTY)
    first = count = 0
    for (_, begin), (limit, finish) in zip(points, points[1:]):
        weights = []
        for index, *_ in glyphs[first:]:
            if index >= limit:
                break
            char = text[index]
            if unicodedata.category(char).startswith("P"):
                weights.append(14)
            else:
                weights.append(10 if unicodedata.east_asian_width(char) in "WF" else 5)
        total = sum(weights)
        duration = finish - begin
        if limit == len(text) and not explicit_end:
            duration = min(duration, max(1800, min(12000, 85 * total)))
        elapsed = 0
        for weight in weights:
            a = begin + duration * elapsed // total
            elapsed += weight
            b = begin + duration * elapsed // total
            if a < b:
                _RECORD.pack_into(data, count * _RECORD.size, a, b, *glyphs[first][1:])
                count += 1
            first += 1
    return bytes(data)


def _render(lines, timing):
    if not isinstance(lines, (tuple, list)) or len(lines) != COUNT:
        raise ValueError("expected five lyric strings")
    texts = tuple(_text(line) for line in lines)
    if not any(texts):
        return bytes(_SIZE + (len(_EMPTY) if timing else 0))
    trailer = _EMPTY if timing else b""
    cr, pa, pc, go = _libraries()
    pixels = c.create_string_buffer(_SIZE)

    with ExitStack() as stack:
        def own(handle, release):
            if not handle:
                raise RuntimeError("Pango/Cairo allocation failed")
            stack.callback(release, handle)
            return handle

        # A8 only consumes source alpha. Cairo's default source is fully opaque.
        surface = own(cr.cairo_image_surface_create_for_data(
            pixels, _A8, WIDTH, COUNT * HEIGHT, WIDTH), cr.cairo_surface_destroy)
        ctx = own(cr.cairo_create(surface), cr.cairo_destroy)
        options = own(cr.cairo_font_options_create(), cr.cairo_font_options_destroy)
        cr.cairo_font_options_set_antialias(options, _GRAY)
        cr.cairo_set_font_options(ctx, options)
        if cr.cairo_status(ctx):
            raise RuntimeError("cannot initialize lyric surface")
        layout = own(pc.pango_cairo_create_layout(ctx), go.g_object_unref)
        font = own(pa.pango_font_description_new(), pa.pango_font_description_free)
        pa.pango_font_description_set_family(font, b"Noto Sans CJK SC")
        pa.pango_font_description_set_weight(font, 600)
        pa.pango_font_description_set_absolute_size(font, 48 * _SCALE)
        pa.pango_layout_set_font_description(layout, font)
        pa.pango_layout_set_auto_dir(layout, 0)  # keep default left alignment
        pa.pango_layout_set_width(layout, (WIDTH - 4) * _SCALE)
        pa.pango_layout_set_wrap(layout, _WORD_CHAR)
        pa.pango_layout_set_height(layout, -2)
        pa.pango_layout_set_ellipsize(layout, _END)
        pa.pango_layout_set_spacing(layout, -6 * _SCALE)
        ink = _Rect()
        for i, text in enumerate(texts):
            if not text:
                continue
            pa.pango_layout_set_text(layout, text, len(text))
            pa.pango_layout_get_pixel_extents(layout, c.byref(ink), None)
            top = i * HEIGHT
            cr.cairo_save(ctx)
            cr.cairo_rectangle(ctx, 0, top, WIDTH, HEIGHT)
            cr.cairo_clip(ctx)
            x, y = max(0, -ink.x), (HEIGHT - ink.height) // 2 - ink.y
            cr.cairo_move_to(ctx, x, top + y)
            pc.pango_cairo_show_layout(ctx, layout)
            cr.cairo_restore(ctx)
            if i == 2 and timing:
                label = text.decode("utf-8")
                cr.cairo_surface_flush(surface)
                active = pixels[top * WIDTH:(top + HEIGHT) * WIDTH]
                trailer = _timing(label, _positions(pa, layout, label, x, y, active), *timing)
        cr.cairo_surface_flush(surface)
        if cr.cairo_status(ctx) or cr.cairo_surface_status(surface):
            raise RuntimeError("cannot draw lyric masks")
    return pixels.raw + trailer
