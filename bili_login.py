"""Bilibili login on the local panel. No account data on the phone keyboard server."""
import subprocess
import tempfile
import threading
import time

import bili_account as account


def _login(output, stop, job):
    def emit(kind, value=""):
        if not stop.is_set():
            output.put(("account", stop, kind, value))

    try:
        if job == "logout":
            account.logout()
            emit("logout")
            return
        if job == "status":
            name = account.status()
            emit("status", name or ("本机账号" if account.active() else ""))
            return
        url, key = account.begin()
        if stop.is_set():
            return
        # No token in argv, logs or a shared temporary directory. Slint
        # decodes the image on its own thread and never sees the login URL.
        with tempfile.TemporaryDirectory(prefix="qr-", dir="/run/slint-os") as folder:
            image = folder + "/login.png"
            subprocess.run(["/usr/bin/qrencode", "-o", image, "-l", "M", "-m", "4", "-s", "10"],
                           input=url.encode("utf-8"), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=True, timeout=3)
            emit("qr", image)
            deadline, failures = time.monotonic() + 180, 0
            while not stop.wait(1.6) and time.monotonic() < deadline:
                try:
                    state = account.poll(key)
                    failures = 0
                except Exception:
                    failures += 1
                    if failures >= 3:
                        raise
                    continue
                if state == "ok":
                    emit("ok")
                    return
                if state == "expired":
                    break
                if state == "confirm":
                    emit("confirm")
            emit("expired")
    except Exception:
        emit("failed", job)


class Login:
    def __init__(self, output, image):
        self.output, self.image = output, image
        self.token = None
        self.checked = False
        self.job = None

    def _stop(self):
        if self.token:
            self.token.set()
            if self.job == "qr":
                account.cancel()
        self.job = self.token = None

    def _start(self, job):
        self._stop()
        self.token = threading.Event()
        self.job = job
        threading.Thread(target=_login, args=(self.output, self.token, job),
                         daemon=True, name="bili-login").start()

    def enter(self, app):
        if self.checked:
            return
        self.checked = True
        if account.active():
            app.bili_account = "本机账号"
            self._start("status")

    def clear(self, app):
        app.bili_login_ready = False
        app.bili_login_qr = self.image()

    def action(self, app, op):
        if self.job == "logout":
            return
        if op == "close":
            if self.job == "qr":
                self._stop()
            app.bili_login_open = False
            self.clear(app)
            return
        if op == "recommend" and app.bili_account:
            app.edit_bili_search(False)
            app._load_feed("", 1, True)
            return
        app.edit_bili_search(False)
        app.cancel_bili_task()
        self.clear(app)
        app.bili_login_open = True
        if op == "logout":
            app.bili_login_status = "正在清除本机登录…"
            self._start("logout")
        elif not app.bili_account:
            app.bili_login_status = "正在获取二维码…"
            self._start("qr")
        else:
            app.bili_login_status = "登录仅保存在这台盒子上，退出后仍保留本地收藏"

    def event(self, app, event):
        _, token, kind, value = event
        if token is not self.token or token.is_set():
            return
        if kind == "qr":
            try:
                app.bili_login_qr = self.image.load_from_path(value)
                app.bili_login_ready = True
                app.bili_login_status = "请用手机哔哩哔哩扫码，并在手机上确认"
            except Exception:
                self._stop()
                app.bili_login_status = "二维码加载失败，请刷新"
            return
        if kind == "confirm":
            app.bili_login_status = "已扫码，请在手机上确认登录"
            return
        self._stop()
        self.clear(app)
        if kind == "status":
            app.bili_account = value
            if not value:
                app.bili_login_open = False
                app._forget_account()
                app.bili_status = "登录已过期，请重新扫码"
        elif kind == "logout":
            app.bili_account = ""
            app.bili_login_open = False
            app._forget_account()
        elif kind == "ok":
            app.bili_account = "本机账号"
            app.bili_login_open = False
            app._recommendations.clear()
            app._load_feed("", 1, True)
            self._start("status")
        elif kind == "expired":
            app.bili_login_status = "二维码已过期，请刷新"
        elif kind == "failed":
            if value == "status":
                app.bili_login_status = "暂时无法核实登录状态"
            elif value == "logout":
                app.bili_login_status = "退出失败，请重试"
            else:
                app.bili_login_status = "登录暂时不可用，请刷新二维码"

