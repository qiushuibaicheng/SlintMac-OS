"""One local text buffer per connection. No history, persistence or clipboard."""


def units(text):
    # LinkPad's Windows receiver checks JavaScript String.length.
    return len(text.encode("utf-16-le")) // 2


class Draft:
    LIMIT = 512

    def __init__(self):
        self.revision = 0
        self.clear()

    def clear(self):
        self.revision += 1
        self.text = ""
        self.caret = 0
        self.full = False

    def edit(self, msg):
        self.revision += 1
        pos, text = self.caret, self.text
        key = msg.get("key")
        self.full = False
        if key == "left":
            self.caret = max(0, pos-1)
        elif key == "right":
            self.caret = min(len(text), pos+1)
        elif key in ("up", "down"):
            self.caret = 0 if key == "up" else len(text)
        elif key == "backspace" and pos:
            self.text = text[:pos-1] + text[pos:]
            self.caret -= 1
        elif key == "delete":
            self.text = text[:pos] + text[pos+1:]
        else:
            value = (msg.get("text") if msg["t"] == "text" else
                     {"space": " ", "tab": "\t", "enter": "\n"}.get(key))
            if not value or any((ord(c) < 32 and c not in "\n\t") or ord(c) == 127
                                or 0xd800 <= ord(c) <= 0xdfff for c in value):
                return
            if units(text) + units(value) > self.LIMIT:
                self.full = True
                return
            self.text = text[:pos] + value + text[pos:]
            self.caret += len(value)
