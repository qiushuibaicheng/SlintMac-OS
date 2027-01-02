"""LinkPad 0.8.2 direct signaling. Use one client per session in a worker.

The discovery profile authenticates the PC but does not grant remote access.
The private signing key never leaves this process. The caller owns the WebRTC
data channel (including ordered ping/pong) and must close us in a finally block.
"""
import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import stat
import tempfile
import threading
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec


_PRIVATE = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
_SECRET = re.compile(r"[a-zA-Z0-9_-]{43}")
_PIN = re.compile(r"[a-f0-9]{64}")
_PAIR = re.compile(r"https://([0-9.]{7,15}):41866/#v1\.([a-zA-Z0-9_-]{43})\.([a-f0-9]{64})")
_PORT = 41866
_STORE = "identity.json"
PROFILE = Path("/etc/slint-linkpad/peer.json")


def wireguard_peer(path=PROFILE):
    """Only the enrolled WireGuard endpoint, never enumerate LAN addresses."""
    from net_profile import wg_interface
    try:
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_size > 2048 or st.st_uid or st.st_mode & 0o022:
            raise ValueError
        profile = json.loads(path.read_bytes())
        host, pin = _route(profile["host"], profile["pin"])
        local = str(ipaddress.IPv4Address(profile["local"]))
        if host == local:
            raise ValueError
    except (KeyError, TypeError, ValueError, OSError, RecursionError):
        raise LinkPadError("缺少有效的电脑发现配置") from None
    try:
        if str(wg_interface().ip) != local:
            raise ValueError
    except (OSError, ValueError):
        raise _Offline("请连接 WireGuard") from None
    return host, pin, local


class LinkPadError(Exception):
    """User-facing message. Never include URL fragments, session keys or SDP."""


class _Offline(LinkPadError):
    pass


def _route(host, pin):
    try:
        ip = ipaddress.IPv4Address(host)
        if (str(ip) == host and any(ip in network for network in _PRIVATE)
                and isinstance(pin, str) and _PIN.fullmatch(pin)):
            return host, pin
    except (ValueError, TypeError):
        pass
    raise LinkPadError("仅支持局域网或 WireGuard 内的 LinkPad 配对链接")


def _b64(data):
    return base64.b64encode(data).decode("ascii")


class _PinnedHTTPS(http.client.HTTPSConnection):
    """Authenticate the exact self-signed leaf before sending ANY HTTP data."""
    def __init__(self, host, pin, timeout):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # Trust comes from the out-of-band pin.
        super().__init__(host, _PORT, timeout=timeout, context=context)
        self._pin = pin

    def connect(self):
        super().connect()
        actual = hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest()
        if not hmac.compare_digest(actual, self._pin):
            self.close()
            raise LinkPadError("电脑证书已变化，请核对后重新配对")


class LinkPadClient:
    def __init__(self, directory="/var/lib/slint-linkpad"):
        self._directory = Path(directory)
        self._key = None
        self._routes = []
        self._session = self._conn = None
        self._source_ip = None
        self.host = self.local_ip = ""
        self._load()

    @property
    def paired(self):
        return bool(self._routes)

    @staticmethod
    def _private(st, kind):
        if not kind(st.st_mode) or (os.name == "posix" and
                (st.st_uid != os.geteuid() or st.st_mode & 0o077)):
            raise LinkPadError("配对目录或密钥权限不安全")

    def _load(self):
        try:
            self._private(self._directory.lstat(), stat.S_ISDIR)
            path = self._directory / _STORE
            info = path.lstat()
            self._private(info, stat.S_ISREG)
            if not 0 < info.st_size <= 4096:
                raise ValueError
            data = json.loads(path.read_bytes())
            if not isinstance(data, dict) or data.get("version") != 1:
                raise ValueError
            key = serialization.load_der_private_key(base64.b64decode(data["key"], validate=True), None)
            if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
                raise ValueError
            routes = data["routes"]
            if not isinstance(routes, list) or len(routes) > 4:
                raise ValueError
            self._routes = [_route(*pair) for pair in routes]
            self._routes.sort(key=lambda pair: pair[0] != os.getenv("SLINT_WG_PC"))
            self._key = key
            if self.paired:
                self.host = self._routes[0][0]
        except FileNotFoundError:
            return
        except (KeyError, ValueError, TypeError, OSError, RecursionError):
            raise LinkPadError("无法读取本机配对信息，请检查目录权限与设备密钥") from None

    def _save(self, key, routes):
        der = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
        data = {"version": 1, "key": _b64(der), "routes": routes}
        try:
            self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._private(self._directory.lstat(), stat.S_ISDIR)
            temp = tempfile.NamedTemporaryFile("w", dir=self._directory, delete=False, encoding="ascii")
            try:
                with temp:
                    json.dump(data, temp)
                    temp.flush()
                    os.fsync(temp.fileno())
                os.replace(temp.name, self._directory / _STORE)
            finally:
                Path(temp.name).unlink(missing_ok=True)
        except OSError:
            raise LinkPadError("无法保存配对信息，请检查目录权限与剩余空间") from None
        self._key, self._routes = key, routes

    def public_key(self):
        """Base64 P-256 SubjectPublicKeyInfo for the PC's local consent UI."""
        if not self._key:
            self._save(ec.generate_private_key(ec.SECP256R1()), [])
        return _b64(self._key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))

    def trust(self, host, pin):
        """Local provisioning only. Never derive a trusted pin from a network probe."""
        route = _route(host, pin)
        if self._session:
            raise LinkPadError("请先断开电脑")
        self.public_key()
        routes = [r for r in self._routes if r[0] != host] + [route]
        routes.sort(key=lambda pair: pair[0] != os.getenv("SLINT_WG_PC"))
        if len(routes) > 4:
            raise LinkPadError("已达到地址上限")
        self._save(self._key, routes)
        self.host = routes[0][0]

    def _disconnect(self):
        if self._conn:
            self._conn.close()
            self._conn = None

    def _post(self, path, body, timeout=4):
        payload = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
        if len(payload) > 65536:
            raise LinkPadError("远程连接数据过长")
        try:
            if not self._conn:
                self._conn = _PinnedHTTPS(self.host, self._pin, timeout)
                if self._source_ip:
                    self._conn.source_address = (self._source_ip, 0)
            conn = self._conn
            if conn.sock is None:
                conn.timeout = timeout
                conn.connect()
            self.local_ip = conn.sock.getsockname()[0]
            if self._source_ip and self.local_ip != self._source_ip:
                self._disconnect()
                raise LinkPadError("WireGuard 通道发生变化，请重新连接")
            conn.sock.settimeout(timeout)
            conn.request("POST", path, payload, {
                "Origin": f"https://{self.host}:{_PORT}", "Content-Type": "application/json",
            })
            response = conn.getresponse()
            raw = response.read(131073)
            if response.status != 200:
                if path == "/box/discover":
                    raise LinkPadError("电脑未开启发现，请检查 LinkPad")
                if path == "/box/request":
                    raise LinkPadError("电脑正在使用或配对已过期，请重试")
                if path == "/poll":
                    raise LinkPadError("电脑已取消请求或其他设备已连接")
                if path in ("/challenge", "/resume"):
                    raise LinkPadError("电脑正在使用、已暂停或未授权，请查看 LinkPad")
                raise LinkPadError("连接已结束，请在电脑上检查配对与授权")
            if len(raw) <= 131072:
                reply = json.loads(raw)
                if isinstance(reply, dict):
                    return reply
        except (OSError, http.client.HTTPException):
            raise _Offline("无法连接电脑，请确认 LinkPad 和网络已开启") from None
        except (ValueError, RecursionError):
            pass
        raise LinkPadError("电脑响应无效，请检查 LinkPad 版本")

    def _resume(self, cancel, routes=None):
        if routes is None:
            routes = self._routes
        if not routes:
            raise LinkPadError("请先配对电脑")
        public = self.public_key()
        for self.host, self._pin in routes:
            if cancel.is_set():
                raise LinkPadError("已取消连接")
            try:
                nonce = self._post("/challenge", {"publicKey": public}).get("nonce")
                break
            except _Offline:
                # Only switch a trusted route before authentication, never after a
                # refusal, a changed fingerprint, or an ambiguous resume result.
                self._disconnect()
        else:
            raise _Offline("电脑未连接，请检查 WireGuard 和 LinkPad")
        if not isinstance(nonce, str) or not _SECRET.fullmatch(nonce):
            raise LinkPadError("电脑身份验证请求无效")
        message = f"LinkPad/resume/v1\n{self._pin}\n{nonce}".encode()
        signature = self._key.sign(message, ec.ECDSA(hashes.SHA256()))
        return self._post("/resume", {"publicKey": public, "nonce": nonce, "signature": _b64(signature)})

    def _discover(self, peer):
        self.host, self._pin, self._source_ip = peer
        info = self._post("/box/discover", {"publicKey": self.public_key()}, timeout=2)
        name = info.get("name")
        state = info.get("state")
        if (not isinstance(name, str) or not name.strip() or len(name)>128
                or not name.isprintable() or state not in ("ready","paired","busy","full")):
            raise LinkPadError("电脑返回了无效的状态")
        return name.strip()[:40], state, info.get("nonce")

    def discover(self):
        """Read-only. No pairing prompts, grants or capture until a user tap."""
        if self._session:
            raise LinkPadError("已连接")
        try:
            name, state, _ = self._discover(wireguard_peer())
            return state, name
        finally:
            self._disconnect()

    def _open_box(self, cancel):
        _, state, nonce = self._discover(wireguard_peer())
        if cancel.is_set():
            raise LinkPadError("已取消连接")
        if state == "busy":
            raise LinkPadError("电脑正在使用，稍后再连接")
        if state == "full":
            raise LinkPadError("电脑已达到授权设备上限")
        if state == "paired":
            # An accepted grant can outlive our last connection attempt.
            return self._resume(cancel, [(self.host,self._pin)]), False
        if not isinstance(nonce,str) or not _SECRET.fullmatch(nonce):
            raise LinkPadError("配对请求已过期")
        data = f"LinkPad/box/v1\n{self._pin}\n{nonce}".encode()
        signature = self._key.sign(data, ec.ECDSA(hashes.SHA256()))
        joined = self._post("/box/request", {"publicKey": self.public_key(),
                                             "nonce": nonce, "signature": _b64(signature)})
        return joined, True

    def connect(self, pair_url="", on_code=None, cancel=None, *, auto=False):
        """Return a complete SDP offer. The pairing URL is single use, never saved."""
        if self._session:
            raise LinkPadError("已在连接电脑")
        cancel = cancel or threading.Event()
        if cancel.is_set():
            raise LinkPadError("已取消连接")
        try:
            pairing = bool(pair_url)
            if auto:
                joined, pairing = self._open_box(cancel)
            elif pair_url:
                match = _PAIR.fullmatch(pair_url.strip()) if isinstance(pair_url, str) else None
                if not match:
                    raise LinkPadError("请输入电脑 LinkPad 复制的完整配对链接")
                host, token, pin = match.groups()
                self.host, self._pin = _route(host, pin)
                joined = self._post("/join", {"token": token, "publicKey": self.public_key(),
                                              "deviceName": "SlintMac OS · RK3528"})
            else:
                joined = self._resume(cancel)
            key = joined.get("key")
            if not isinstance(key, str) or not _SECRET.fullmatch(key):
                raise LinkPadError("电脑未返回有效会话")
            self._session = key
            if pairing:
                code = joined.get("code")
                if not isinstance(code, str) or not re.fullmatch("[0-9]{6}", code):
                    raise LinkPadError("配对码无效，请重试")
                if on_code and not cancel.is_set():
                    on_code(code)
            deadline = time.monotonic() + (76 if pairing else 30)
            while not cancel.is_set() and time.monotonic() < deadline:
                info = self._post("/poll", {"key": key})
                if pairing and info.get("remembered") is True:
                    keep = [r for r in self._routes if r[0] != self.host]
                    self._save(self._key, [(self.host, self._pin), *keep[:3]])
                    pairing = False
                if cancel.is_set():
                    break
                if "offer" in info:
                    return _direct_sdp(info["offer"], self.host)
                cancel.wait(.32 if info.get("phase") == "pending" else .12)
            raise LinkPadError("已取消连接" if cancel.is_set() else "电脑未响应，请重新连接")
        except Exception:
            self.close()
            raise

    def answer(self, sdp):
        if not self._session:
            raise LinkPadError("尚未连接电脑")
        try:
            self._post("/answer", {"key": self._session, "answer": _direct_sdp(sdp, self.local_ip)})
        finally:
            self._disconnect()  # No HTTPS socket is needed during streaming.

    def close(self):
        """Best effort release of our session only, including during setup."""
        self._disconnect()
        key, self._session = self._session, None
        if key:
            try:
                self._post("/bye", {"key": key}, timeout=1)
            except LinkPadError:
                pass
            finally:
                self._disconnect()


def _direct_sdp(sdp, address):
    """Mirror LinkRoute on both sides. No other interfaces or relay candidates."""
    if not (isinstance(sdp, str) and len(sdp) <= 60000 and sdp.startswith("v=0")
            and "\0" not in sdp and not re.search(r"\r(?!\n)|\n[ \t]", sdp)):
        raise LinkPadError("远程连接数据无效")
    lines, found = [], False
    for line in sdp.splitlines():
        if line.lower().startswith("a=candidate"):
            parts = line.split()
            if (len(parts) < 8 or parts[2].lower() != "udp" or parts[4] != address
                    or not re.fullmatch("[0-9]{4,5}", parts[5]) or not 1024 <= int(parts[5]) < 65536
                    or parts[6:8] != ["typ", "host"]):
                continue
            line = " ".join(parts[:8])
            found = True
        elif line.lower().startswith("a=remote-candidates"):
            continue
        lines.append(line)
    if not found:
        raise LinkPadError("未找到同一网卡的视频通道，请检查网络和防火墙")
    return "\r\n".join(lines) + "\r\n"
