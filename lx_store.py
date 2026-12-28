"""Private, single-writer storage for user-supplied LX scripts. Text only."""
from dataclasses import asdict, dataclass, field, replace
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import unicodedata
import uuid


ROOT = Path("/var/lib/slint-music/sources")
MAX_CODE = 512 << 10
MAX_TOTAL = 3 << 20
MAX_ITEMS = 12
# A JSON control escape can take six bytes. Keep a bounded metadata allowance.
_MAX_JSON = 6 * MAX_TOTAL + (1 << 20)
_LINK = re.compile(r"(?i)(?:[a-z][a-z0-9+.-]{0,24}://|//|www\.|data:|mailto:)\S*")
_CORRUPT = "脚本库格式异常，未更改数据"
_PERMISSION = "脚本库权限异常"
_MISSING = "未找到脚本，请刷新"


class StoreError(ValueError):
    """Fixed messages only. Never include script content or source addresses."""


@dataclass(frozen=True)
class Item:
    id: str
    name: str = field(repr=False)
    version: str = field(repr=False)
    author: str = field(repr=False)
    description: str = field(repr=False)
    code: str = field(repr=False)
    url: str = field(repr=False)
    platforms: tuple[str, ...] = field(repr=False)
    enabled: bool
    binding: str = field(default="", repr=False)
    folder: bool = False

    @property
    def bindable(self):
        """A manual connection belongs to a script without a declared directory."""
        if self.platforms == ("library",):
            return False
        head = re.match(r"\s*/\*[*!](.*?)\*/", self.code.lstrip("\ufeff")[:16384], re.S)
        return not (head and re.search(r"(?m)^[ \t*]*@library\b", head[1]))


def _label(value, limit):
    if not isinstance(value, str):
        return ""
    value = " ".join(value[:4096].split())
    value = "".join(c for c in value if not unicodedata.category(c).startswith("C"))
    return " ".join(_LINK.sub(" ", value).split())[:limit].strip()


def _item(id, code, info, url, enabled, binding="", folder=False):
    if (not isinstance(id, str) or not re.fullmatch("[0-9a-f]{32}", id)
            or not isinstance(info, dict) or type(enabled) is not bool):
        raise StoreError(_CORRUPT)
    if not isinstance(code, str) or not code.lstrip("\ufeff").strip() or "\0" in code:
        raise StoreError("请输入有效的脚本文本")
    try:
        if len(code) > MAX_CODE or len(code.encode("utf-8")) > MAX_CODE:
            raise StoreError("单个脚本不能超过 512 KiB")
    except UnicodeEncodeError:
        raise StoreError("请使用 UTF-8 脚本") from None
    if (not isinstance(url, str) or len(url) > 4096
            or any(c.isspace() or unicodedata.category(c).startswith("C") for c in url)):
        raise StoreError("脚本地址无效")
    name = _label(info.get("name"), 64)
    if not name:
        raise StoreError("脚本缺少名称")
    platforms = info.get("platforms")
    values = platforms[:64] if isinstance(platforms, list) else ()
    labels = dict.fromkeys(text for v in values if (text := _label(v, 32)))
    item = Item(id, name, _label(info.get("version"), 32), _label(info.get("author"), 64),
                _label(info.get("description"), 240), code, url, tuple(labels)[:16], enabled, binding)
    if type(folder) is not bool:
        raise StoreError(_CORRUPT)
    if binding != "":
        _validate_binding(item, binding)
    if folder:
        from music_folder import base
        if not enabled or not base(item):
            raise StoreError(_CORRUPT)
        item = replace(item, folder=True)
    return item


def _validate_binding(item, binding):
    from music_online import link
    if (not item.bindable or not isinstance(binding, str)
            or any(unicodedata.category(c).startswith("C") for c in binding)
            or not link(binding)):
        raise StoreError("请使用有效的个人曲库链接")


def _check(items):
    if len(items) > MAX_ITEMS:
        raise StoreError("最多保留 12 个脚本")
    if sum(len(t.code.encode("utf-8")) for t in items) > MAX_TOTAL:
        raise StoreError("脚本总量不能超过 3 MiB")
    if (len({t.id for t in items}) != len(items) or len({t.code for t in items}) != len(items)
            or sum(t.enabled for t in items) > 1):
        raise StoreError(_CORRUPT)


class Store:
    def __init__(self, root=None):
        self.root = ROOT if root is None else Path(root).absolute()
        self.path = self.root / "sources.json"
        self._system = self.root == ROOT
        self._uid = 0 if self._system else getattr(os, "geteuid", lambda: 0)()

    def _private(self, info, directory=False):
        if (getattr(info, "st_file_attributes", 0) & 0x400
                or not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
                or (not directory and info.st_nlink != 1)):
            raise StoreError(_PERMISSION)
        if os.name == "posix" and (info.st_uid != self._uid or
                                  stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)):
            raise StoreError(_PERMISSION)

    def _folder(self):
        if self._system:
            if os.name != "posix" or os.geteuid() != 0:
                raise StoreError(_PERMISSION)
            self.root.parent.mkdir(mode=0o700, exist_ok=True)
            parent = self.root.parent.lstat()
            if not stat.S_ISDIR(parent.st_mode) or parent.st_uid or parent.st_mode & 0o022:
                raise StoreError(_PERMISSION)
        self.root.mkdir(mode=0o700, exist_ok=True)
        self._private(self.root.lstat(), directory=True)

    def list(self) -> tuple[Item, ...]:
        try:
            self._folder()
            try:
                self._private(self.path.lstat())
            except FileNotFoundError:
                return ()
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            with os.fdopen(os.open(self.path, flags), "rb") as f:
                info = os.fstat(f.fileno())
                self._private(info)
                if not 0 < info.st_size <= _MAX_JSON:
                    raise StoreError(_CORRUPT)
                data = json.loads(f.read(_MAX_JSON + 1).decode("utf-8"))
            rows = data["items"]
            if (data["version"] != 1 or not isinstance(rows, list) or len(rows) > MAX_ITEMS
                    or not all(isinstance(row, dict) for row in rows)):
                raise StoreError(_CORRUPT)
            items = tuple(_item(r["id"], r["code"], r, r["url"], r["enabled"],
                                r.get("binding", ""),r.get("folder",False)) for r in rows)
            _check(items)
            return items
        except StoreError:
            raise
        except OSError:
            raise StoreError("无法读取脚本库") from None
        except (ValueError, TypeError, KeyError, RecursionError):
            raise StoreError(_CORRUPT) from None

    def _save(self, items):
        _check(items)
        pending = None
        try:
            fd, pending = tempfile.mkstemp(prefix=".sources-", dir=self.root)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                if os.name == "posix":
                    os.fchmod(fd, 0o600)
                self._private(os.fstat(fd))
                json.dump({"version": 1, "items": [asdict(t) for t in items]}, f,
                          ensure_ascii=False, separators=(",", ":"))
                f.flush()
                os.fsync(fd)
            os.replace(pending, self.path)
            pending = None
        except OSError:
            raise StoreError("无法保存脚本，请检查存储空间") from None
        finally:
            if pending is not None:
                try:
                    os.unlink(pending)
                except OSError:
                    pass

    def active(self) -> Item | None:
        return next((t for t in self.list() if t.enabled), None)

    def bind(self, expected: Item, url: str) -> Item:
        """Only commit the exact version the user previewed. Empty means unlink."""
        items = list(self.list())
        if expected not in items:
            raise StoreError("音源已变化，请返回列表重新选择")
        if url != "":
            _validate_binding(expected, url)
        updated = replace(expected, binding=url, folder=False)
        if updated != expected:
            items[items.index(expected)] = updated
            self._save(items)
        return updated

    def put(self, code: str, info: dict, url: str = "", replace_id: str = "") -> Item:
        items = list(self.list())
        index = next((i for i, t in enumerate(items) if t.id == replace_id), None)
        if replace_id != "" and index is None:
            raise StoreError(_MISSING)
        old = items[index] if index is not None else None
        # Never accept a connection from script metadata or transfer one
        # to replacement code. Only bind() can grant a manual connection.
        new = _item(old.id if old else uuid.uuid4().hex, code, info, url,
                    old.enabled if old else False)
        for t in items:
            if t.code == code and t.id != replace_id:
                if old:
                    raise StoreError("其他条目已有相同脚本")
                return t  # Re-importing cannot change the existing update URL.
        if old:
            items[index] = new
        else:
            items.append(new)
        self._save(items)
        return new

    def select(self, id: str, *, folder=None):
        items = self.list()
        if id != "" and not any(t.id == id for t in items):
            raise StoreError(_MISSING)
        if folder is not None:
            from music_folder import base
            if folder not in items or folder.id != id or not base(folder):
                raise StoreError("音源已变化，请核对后再启用")
        changed = tuple(replace(t, enabled=t.id == id, folder=t==folder) for t in items)
        if changed != items:
            self._save(changed)

    def remove(self, id: str):
        items = self.list()
        kept = [t for t in items if t.id != id]
        if len(kept) == len(items):
            raise StoreError(_MISSING)
        self._save(kept)
