"""Manual source management. Only this controller writes the private registry."""
from dataclasses import replace
import queue
import threading

import lx_host
import lx_import
import lx_store
import music_library
import music_online
import music_folder
from music_panel import _qr, phone_url, phone_reply

_SLOTS = threading.BoundedSemaphore(2)
_WRITER = threading.Lock()


def _kind(item):
    if music_online.direct(item):
        return "在线曲库"
    if item.binding:
        return "已关联曲库"
    if music_folder.base(item):
        return "个人目录"
    return "脚本和曲库" if music_online.location(item) else "仅解析"


class Manager:
    def __init__(self, panel, store=None):
        self.panel = panel
        self.ui, self.slint = panel.ui, panel.slint
        self.store = store or lx_store.Store()
        self._answers = queue.SimpleQueue()
        self.ticket = None
        self.close()

    def _clear_link(self):
        self.link = ""
        self.images = queue.SimpleQueue()
        a = self.ui
        a.src_has_qr = False
        a.src_zoom = False
        a.src_received = 0
        a.src_phone = a.src_origin = ""
        a.src_qr = self.slint.Image()

    def close(self):
        if self.ticket:
            self.ticket.set()
        self.ticket = None
        self._clear_link()
        self._answers = queue.SimpleQueue()
        self.rows = ()
        self.current = self.candidate = None
        a = self.ui
        a.src_mode = a.src_offset = a.src_total = 0
        a.src_busy = a.src_selected = a.src_online = False
        a.src_title = a.src_detail = a.src_tip = ""
        a.src_notes = self.slint.ListModel([])
        a.src_labels = self.slint.ListModel([])

    def _task(self, text, job, accept, writing=False):
        if self.ticket:
            return
        self.writing = writing
        event = self.ticket = threading.Event()
        answers = self._answers
        a = self.ui
        a.src_busy, a.src_tip = True, text

        def work():
            if not _SLOTS.acquire(blocking=False):
                answers.put((event,accept,None,"任务繁忙，请稍后重试"))
                return
            try:
                if writing:
                    with _WRITER:
                        if event.is_set():
                            return
                        result = job(event.is_set)
                else:
                    result = job(event.is_set)
                if not event.is_set():
                    answers.put((event,accept,result,""))
            except (lx_import.SourceError,lx_host.ScriptError,lx_store.StoreError) as exc:
                answers.put((event,accept,None,str(exc)))
            except Exception:
                answers.put((event,accept,None,"操作失败，请检查网络或音源格式"))
            finally:
                _SLOTS.release()
        try:
            threading.Thread(target=work, name="lx-control",daemon=True).start()
        except (OSError,RuntimeError):
            answers.put((event,accept,None,"暂时无法启动任务"))

    def _address(self):
        a = self.ui
        network = (a.src_mode,a.ip_text,a.wg_ip_text)
        if a.src_phone and network == getattr(self,"_network",None):
            return
        self._network = network
        a.src_zoom = False
        url = phone_url(a,"bind" if a.src_mode==8 else "add")
        self.images = queue.SimpleQueue()
        a.src_phone = url or "请先连接网络"
        a.src_has_qr = False
        a.src_qr = self.slint.Image()
        if url:
            try:
                threading.Thread(target=_qr,args=(url,self.images),daemon=True).start()
            except (RuntimeError,OSError):
                self.images.put((url,None))

    def poll(self):
        a = self.ui
        if a.src_mode in (2,8):
            self._address()
            if not self.images.empty():
                url, data = self.images.get()
                if url == a.src_phone and data is not None:
                    a.src_qr = self.slint.Image.load_from_array(data)
                    a.src_has_qr = True
                elif url == a.src_phone and not self.link:
                    a.src_tip = "二维码生成失败，请用手机浏览器打开下方地址"
        while not self._answers.empty():
            event, accept, value, error = self._answers.get()
            if self.ticket is event:
                self.ticket = None
                a.src_busy, a.src_tip = False, error
                if not error:
                    accept(value)

    def phone(self, data):
        a = self.ui
        if a.src_mode not in (2,8):
            return phone_reply(False,"请在盒子上点「关联曲库」或「在线导入」")
        if self.ticket:
            return phone_reply(False,"正在检查，请稍后再发")
        if data.get("action") == "type":
            # Each submission is a complete replacement. Never expose the path or query.
            value = data.get("text","")
            if not isinstance(value,str) or not value.strip():
                return phone_reply(False,"请输入链接")
            self.link = value.strip()[:4097]
        elif data.get("key") == "clear":
            self.link = ""
        elif data.get("key") == "BackSpace":
            self.link = self.link[:-1]
        else:
            return phone_reply(False,"核对链接后，请在盒子上点检查")
        a.src_zoom = False
        a.src_received = len(self.link)
        if self.link and a.src_mode==2:
            from urllib.parse import urlsplit
            try:
                parsed = urlsplit(self.link)
                if parsed.hostname in ("github.com","www.github.com"):
                    a.src_origin = ""
                    a.src_tip = "这是 GitHub 网页。请复制脚本的 Raw 文件直链。"
                    return phone_reply(False,a.src_tip)
            except ValueError:
                pass
        library = music_online.link(self.link)
        a.src_origin = library if a.src_mode == 8 else library or lx_import.links(self.link)
        if not self.link:
            a.src_tip = ""
            return phone_reply(True,"已清空")
        if not a.src_origin:
            if len(self.link)>4096:
                error = "链接超过 4096 个字符，请缩短后再发"
            elif a.src_mode==8 and self.link.lower().split("?",1)[0].endswith(".js"):
                error = "这是脚本，请用「在线导入」。关联曲库需要 M3U、M3U8 或 JSON 目录"
            elif a.src_mode==8:
                error = "请发送完整的 .m3u、.m3u8 或 .json 曲库直链"
            else:
                error = "请发送完整的曲库或 JS 脚本链接"
            a.src_tip = error
            return phone_reply(False,"盒子已收到文字。"+error)
        button = "检查曲库" if a.src_mode==8 else "检查音源"
        a.src_tip = ("已收到曲库链接" if library else "已收到脚本链接")+"，核对域名后点「"+button+"」"
        return phone_reply(True,"盒子已收到链接，请在盒子上点「"+button+"」")

    def _list(self, local=False, message=""):
        self._clear_link()
        self.candidate = None
        if not local:
            self.current = None
        self.ui.src_mode = 3 if local else 1
        self.rows = ()
        self._page(0)
        def display(rows):
            self.rows = rows
            self._page(0)
            self.ui.src_tip = message
        def read(_):
            if local:
                return lx_import.local_names()
            with _WRITER:
                return self.store.list()
        self._task("正在读取收件箱…" if local else "正在读取自定义源…", read, display)

    def _page(self, offset):
        a = self.ui
        a.src_total = len(self.rows)
        a.src_offset = max(0,min(offset,(len(self.rows)-1)//5*5))
        rows = self.rows[a.src_offset:a.src_offset+5]
        if a.src_mode == 3:
            labels = list(rows)
            notes = ["收件箱    ·    检查后手动导入"] * len(rows)
        else:
            labels = [t.name for t in rows]
            notes = [("当前启用" if t.enabled else "未启用") + "    ·    " +
                     _kind(t) + "    ·    " + (t.version or "未填写版本") for t in rows]
        a.src_notes = self.slint.ListModel(notes)
        a.src_labels = self.slint.ListModel(labels)

    def _detail(self, mode, entry, message="", count=0):
        a = self.ui
        a.src_mode = mode
        a.src_title, a.src_online, a.src_selected = entry.name, bool(entry.url), entry.enabled
        # The import screen shows only the hostname. A detail screen reuses
        # this label for the type of source, never a URL or private key.
        kind = a.src_origin = _kind(entry)
        address = (music_online.link(entry.url) or lx_import.links(entry.url)) if entry.url else "收件箱"
        version = entry.version or "未填写"
        if mode == 7:
            version = (self.current.version or "未填写") + "  →  " + version
        if mode in (9,10):
            a.src_detail = "\n".join([
                "曲库    " + music_online.link(entry.binding),
                "曲目    " + str(count) + " 首" if mode == 9 else "解除后不再从此目录加载歌曲。",
                "关联地址仅保存在盒子上，更新脚本后需要重新关联。" if mode == 9
                else "保留原脚本和启用状态，不删除服务器上的文件。"])
        elif kind == "在线曲库":
            a.src_detail = "\n".join([
                "曲目    " + version[:44], "来源    " + address[:40],
                "启用后在「在线」搜索歌名或歌手，点歌时再读取音频。",
                "曲库链接仅保存在盒子上。"])
        else:
            a.src_detail = "\n".join([
                "版本    " + version[:44], "作者    " + (entry.author[:26] or "未填写"),
                "来源    " + address[:40], "接口    " + "  /  ".join(entry.platforms),
                "曲库    " + music_online.link(entry.binding) if entry.binding
                else entry.description[:52] or "暂无说明"])
        a.src_tip = message
        if mode == 7 and self.current.binding:
            a.src_tip = "更新脚本会解除当前曲库关联，请在更新后重新关联。"
        elif mode == 5 and kind == "仅解析" and not entry.bindable:
            a.src_origin = "曲库声明无效"
            a.src_tip = "请检查脚本的曲库声明和来源域名。"
        elif not message and mode in (4,5,7) and kind == "仅解析":
            a.src_tip = "脚本只负责解析。启用后在音乐搜索结果中双击歌曲，由脚本联网解析播放地址。"
        elif not message and kind=="个人目录":
            a.src_tip = ("点「启用点播」允许播放此脚本同目录下的个人音频。无需另传歌单。"
                         if not entry.enabled else
                         "点搜索结果的「点播」，仅从个人文件夹读取音频。" if entry.folder else
                         "脚本已更新。请先停用，再核对并启用点播。")
        elif not message and mode == 5 and entry.binding:
            a.src_tip = "返回音乐后点「在线」搜索曲库" if entry.enabled else "启用后可在「在线」搜索已关联的曲库。"
        elif not message and mode in (4,5,7) and kind == "脚本和曲库":
            a.src_tip = "脚本声明了同站曲库。启用后可在「在线」加载该目录。"
        elif not message and mode == 4 and entry.url:
            a.src_tip = "确认后保存曲库地址。点「启用」即可切换到此曲库。"

    def _check_binding(self):
        old, url = self.current, self.link
        if not old or not old.bindable or not music_online.link(url):
            return
        def inspect(cancelled):
            try:
                return len(music_online.read(url,cancelled,old))
            except music_library.LibraryError as exc:
                raise lx_import.SourceError(str(exc)) from None
        def preview(count):
            self.candidate = replace(old,binding=url)
            self._clear_link()
            self._detail(9,self.candidate,count=count)
        self._task("正在检查曲库目录…",inspect,preview)

    def _save_binding(self, url):
        old = self.current
        def saved(item):
            self.current, self.candidate = item,None
            message = ("已解除曲库关联" if not url else
                       "已关联，返回音乐后点「在线」搜索" if item.enabled else
                       "已关联，启用此音源后可在「在线」搜索")
            self._detail(5,item,message)
        self._task("正在保存…",lambda _:self.store.bind(old,url),saved,True)

    def _probe(self, url="", filename=""):
        old = self.current
        # A saved LX endpoint may have an arbitrary suffix. Never change its
        # type during a refresh, even if its original path ends in .json.
        library = music_online.direct(old) if old else bool(music_online.link(url))
        def probe(cancelled):
            if library:
                code, info = music_online.inspect_link(url,cancelled)
            else:
                code = lx_import.read_local(filename) if filename else lx_import.fetch(url,cancelled)
                info = lx_host.run(code,cancelled=cancelled)
                if old and old.code == code:
                    raise lx_host.ScriptError("脚本内容未变化，已保留当前版本")
            return lx_store.Item(old.id if old else "", info["name"],info["version"],info["author"],
                                 info["description"],code,url,tuple(info["platforms"]),bool(old and old.enabled))
        def preview(item):
            self.candidate = item
            self._clear_link()
            self._detail(7 if old else 4,item)
        self._task("正在读取曲库目录…" if library else "正在隔离环境中检查脚本…",probe,preview)

    def _commit(self):
        item = self.candidate
        if not item:
            return
        info = dict(name=item.name,version=item.version,author=item.author,
                    description=item.description,platforms=list(item.platforms))
        def save(_):
            return self.store.put(item.code,info,item.url,item.id)
        def saved(result):
            self.current, self.candidate = result,None
            self._detail(5,result,"已更新，保留原启用状态" if item.id else
                         "已在音源库中，当前已启用" if result.enabled else "已保存。点「启用」使用此音源。")
        self._task("正在保存…",save,saved,True)

    def _back(self):
        a = self.ui
        if self.ticket:
            self.ticket.set()
            self.ticket = None
            a.src_busy = False
            if self.writing:
                # The atomic commit may have completed just before Back. Never
                # show a cached entry in this case. Re-read after the writer.
                self._list()
                return
        if a.src_mode == 1:
            self.close()
        elif self.current and a.src_mode in (3,6,7,8,9,10):
            self.candidate = None
            self._clear_link()
            self._detail(5,self.current)
        else:
            self._list()

    def action(self, name, n):
        a, old = self.ui, self.current
        mode = a.src_mode
        if name == "src-zoom" and mode in (2,8) and a.src_has_qr:
            a.src_zoom = bool(n)
        elif name == "src-back" and a.src_zoom:
            a.src_zoom = False
        elif name == "src-back":
            self._back()
        elif self.ticket:
            return
        elif name == "src-open" and not mode:
            self._list()
        elif ((name == "src-online" and mode == 1)
              or (name == "src-bind" and mode == 5 and old and old.bindable)):
            self._clear_link()
            a.src_mode, a.src_tip = (8 if mode == 5 else 2),""
            self._address()
        elif name == "src-local" and (mode == 1 or (mode == 5 and old and not old.url)):
            self._list(True)
        elif name == "src-inbox" and mode == 3:
            self.close()
            self.panel.action("inbox",0)
        elif name == "src-unbind" and mode == 5 and old and old.binding:
            self._detail(10,old)
        elif name == "src-clear" and mode in (2,8):
            self.phone({"key":"clear"})
        elif name == "src-check" and mode == 8 and a.src_origin:
            self._check_binding()
        elif name == "src-confirm" and mode == 9 and old and self.candidate:
            self._save_binding(self.candidate.binding)
        elif name == "src-confirm" and mode == 10 and old and old.binding:
            self._save_binding("")
        elif name == "src-check" and mode == 2 and a.src_origin:
            self._probe(url=self.link)
        elif name == "src-page" and mode in (1,3):
            self._page(a.src_offset + 5*n)
        elif (name == "src-row" and mode in (1,3) and
              a.src_offset <= n < min(len(self.rows),a.src_offset+5)):
            if mode == 1:
                self.current = self.rows[n]
                self._detail(5,self.current)
            else:
                self._probe(filename=self.rows[n])
        elif (name == "src-commit" and mode == 4) or (name == "src-confirm" and mode == 7):
            self._commit()
        elif name == "src-toggle" and mode == 5 and old:
            folder = not old.enabled and bool(music_folder.base(old))
            def toggle(cancelled):
                if not old.enabled and not music_online.direct(old):
                    lx_host.run(old.code,cancelled=cancelled)
                if not cancelled():
                    if folder:
                        self.store.select(old.id,folder=old)
                    else:
                        self.store.select("" if old.enabled else old.id)
            message = ("已停用" if old.enabled else
                       "已启用个人目录，返回后搜索歌名即可点播" if folder else
                       "已启用，返回音乐后搜索曲库" if music_online.location(old) else
                       "已启用解析脚本，返回音乐后搜索并双击播放")
            self._task("正在切换音源…",toggle,lambda _:self._list(message=message),True)
        elif name == "src-update" and mode == 5 and old:
            if old.url:
                self._probe(url=old.url)
            else:
                self._list(True)
        elif name == "src-delete" and mode == 5 and old:
            self._detail(6,old)
        elif name == "src-confirm" and mode == 6 and old:
            self._task("正在删除…",lambda _:self.store.remove(old.id),
                       lambda _:self._list(message="已删除音源"),True)

