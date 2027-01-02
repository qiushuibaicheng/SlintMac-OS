"""Window order and geometry in Slint logical pixels. No resources or event loop."""
from dataclasses import dataclass, asdict

SESSION = "/run/slint-os/workspace.json"
NORMAL, LEFT, RIGHT, FULL = range(4)
MIN_W, MIN_H = 460, 390
NAMES = ("活动监视器", "哔哩哔哩", "专注时钟", "音乐", "系统设置", "启动台", "收件箱", "动态壁纸", "抖音", "电脑")


@dataclass
class Window:
    tab: int
    space: int
    x: int
    y: int
    w: int
    h: int
    mode: int = NORMAL
    hidden: bool = False


class Workspace:
    """One live instance of each built-in tool. Order runs back to front."""

    def __init__(self, width=1138, height=853):
        self.width, self.height = width, height
        self.space = 0
        self.peek = False
        self.order = {}

    @property
    def visible(self):
        return [] if self.peek else [k for k, v in self.order.items()
                                     if v.space == self.space and not v.hidden]

    @property
    def active(self):
        return (self.visible or [-1])[-1]

    def fit(self, v):
        v.w = min(self.width - 12, max(MIN_W, v.w))
        v.h = min(self.height - 164, max(MIN_H, v.h))
        v.x = max(6, min(self.width - v.w - 6, v.x))
        v.y = max(48, min(self.height - v.h - 112, v.y))

    def frame(self, k):
        v = self.order[k]
        if v.mode == FULL:
            return 0, 44, self.width, self.height - 44
        if v.mode in (LEFT, RIGHT):
            return (8 if v.mode == LEFT else self.width // 2 + 4,
                    52, self.width // 2 - 12, self.height - 168)
        return v.x, v.y, v.w, v.h

    def drag_size(self, k):
        """Suggested floating size in logical pixels, applied only on drop."""
        # Always start from the saved normal frame. A maximized or tiled
        # display rect would erase smaller user dimensions on the first drag.
        v = self.order[k]
        width = max(MIN_W, round(self.width * 840 / 1138))
        height = max(MIN_H, round(self.height * 548 / 853))
        return min(v.w, width), min(v.h, height)

    def show(self, k):
        if k not in range(10):
            return
        if k in self.order:
            v = self.order.pop(k)
            self.space = v.space
        else:
            # Share a resting frame so a full-size front window completely
            # culls its predecessors. User-moved frames keep their positions.
            v = Window(k, self.space, 34, 63,
                       self.width - 68, self.height - 179)
            self.fit(v)
        if v.mode in (LEFT,RIGHT):
            other = next((t for t,w in reversed(self.order.items())
                          if w.space == self.space and not w.hidden and w.mode == 3-v.mode),None)
            if other is not None:
                self.order[other] = self.order.pop(other)
        v.hidden = self.peek = False
        self.order[k] = v

    def switch(self, space):
        self.space = space % 3
        self.peek = False

    def move(self, k, space):
        if k in self.order and space in range(3):
            self.order[k].space = space
            self.show(k)

    def desktop(self):
        self.peek = bool(self.visible)

    def cycle(self, reverse=False):
        keys = [k for k in self.order if self.order[k].space == self.space]
        if keys:
            if self.active in keys:
                keys.remove(self.active)
            if keys:
                self.show(keys[0 if reverse else -1])

    def layout(self, k, mode):
        if k in self.order and mode in range(4):
            v = self.order[k]
            if mode == FULL:
                if v.mode == FULL:
                    v.mode = getattr(v, "_prior", NORMAL)
                else:
                    v._prior, v.mode = v.mode, FULL
            else:
                v.mode = NORMAL if v.mode == mode else mode
            self.show(k)

    def pair(self, a, b):
        if a == b or a not in range(10) or b not in range(10):
            return
        space = self.space
        for k, mode in ((b, RIGHT), (a, LEFT)):
            self.show(k)
            self.order[k].space, self.order[k].mode = space, mode
            self.space = space

    def geometry(self, k, x, y, w, h, snap=0):
        if k != self.active or k < 0 or snap not in range(4):
            return
        v = self.order[k]
        if snap:
            if snap == FULL and v.mode != FULL:
                v._prior = v.mode
            v.mode = snap
            if snap in (LEFT, RIGHT):
                # Raise the matching half as the title bar buttons do, even
                # when a fullscreen window currently covers that half.
                self.show(k)
        else:
            v.mode = NORMAL
            v.x, v.y, v.w, v.h = map(round, (x, y, w, h))
            self.fit(v)

    def stack(self):
        """Skip covered windows, including anything under two nonoverlapping halves."""
        front = []
        halves = set()
        for k in reversed(self.visible):
            mode = self.order[k].mode
            if mode in halves:
                continue
            x, y, w, h = self.frame(k)
            if not any(a <= x and b <= y and a+c >= x+w and b+d >= y+h
                       for a,b,c,d in map(self.frame, front)):
                front.append(k)
            if mode == FULL:
                break
            if mode in (LEFT, RIGHT):
                halves.add(mode)
                if len(halves) == 2:
                    break
        return front[::-1]

    def state(self):
        return {"version": 1, "space": self.space, "peek": self.peek,
                "windows": [dict(asdict(v), prior=getattr(v, "_prior", 0))
                            for v in self.order.values()]}

    @classmethod
    def restore(cls, state, *, size=()):
        # Fit saved windows against the current logical screen, including on
        # the first frame after the player returns control to the desktop.
        result = cls(*size)
        if not isinstance(state, dict) or type(state.get("version")) is not int or state["version"] != 1:
            return result
        try:
            space, windows = state["space"], state["windows"]
            if type(space) is not int or space not in range(3) or len(windows) > 10:
                return cls(*size)
            result.switch(space)
            result.peek = state.get("peek") is True
            for row in windows:
                if any(type(row[key]) is not int for key in ("tab","mode","space","x","y","w","h")):
                    return cls(*size)
                v = Window(**{key: row[key] for key in Window.__dataclass_fields__})
                if (v.tab not in range(10) or v.tab in result.order or v.mode not in range(4)
                        or v.space not in range(3) or type(v.hidden) is not bool):
                    return cls(*size)
                if type(row.get("prior")) is int and row["prior"] in (1, 2):
                    v._prior = int(row["prior"])
                result.fit(v)
                result.order[v.tab] = v
        except (TypeError, ValueError, KeyError):
            return cls(*size)
        return result


# Keep the search index static. Never scan disks, clipboard or browsing history.
COMMANDS = [
    (1, "哔哩哔哩", "视频 b站 bilibili bili bz", "go", 1),
    (8, "抖音", "视频 douyin dy", "go", 8),
    (3, "音乐", "歌曲 歌单 播放 曲库 music m3u yinyue", "go", 3),
    (4, "声音与蓝牙", "蓝牙耳机 音量 bluetooth lanya ly", "settings", 1),
    (2, "专注时钟", "时钟 时间 计时 番茄 clock timer focus", "go", 2),
    (5, "启动台", "应用 app launchpad yy", "go", 5),
    (7, "动态壁纸", "桌面 wallpaper bizhi bz", "go", 7),
    (9, "电脑", "远程控制 LinkPad linkpad windows pc 连接", "go", 9),
    (0, "活动监视器", "cpu 内存 性能 monitor", "go", 0),
    (6, "收件箱", "投送 传输 inbox sjx", "go", 6),
    (4, "系统设置", "wifi 网络 settings sz shezhi", "settings", 0),
    (4, "外观与动效", "主题 颜色 减少动态效果 动画 深色 浅色 theme dark light motion", "settings", 2),
    (1, "双屏浏览", "视频 分屏 哔哩哔哩 抖音", "pair", 1),
    (0, "监视器与设置", "分屏 负载 系统", "pair", 0),
]


def search(query):
    q = query.strip().lower()
    return [i for i, (_, name, keys, _, _) in enumerate(COMMANDS)
            if q in name.lower() or q in keys][:6]

