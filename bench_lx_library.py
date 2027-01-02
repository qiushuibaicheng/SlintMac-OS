"""Device integration probe for a disposable private library. Never contacts a provider."""
import contextlib
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import wave
import zlib
from http.server import HTTPServer,BaseHTTPRequestHandler

import launcher
import lx_panel
import lx_store
import lx_personal
import music_catalog as cat
import music_art
import music_player
import music_panel
import music_providers
import slint

def test():
    addr = next(i for i in subprocess.check_output(["hostname","-I"],text=True).split()
                if i.startswith(("192.168.","10.")))
    sound = io.BytesIO()
    with wave.open(sound,"wb") as w:
        w.setparams((1,2,44100,0,"NONE","NONE"))
        w.writeframes(bytes(44100*2*9))
    def chunk(key, raw):
        return struct.pack("!I",len(raw))+key+raw+struct.pack("!I",zlib.crc32(key+raw))
    img = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR",struct.pack("!IIBBBBB",8,8,8,2,0,0,0))
           + chunk(b"IDAT",zlib.compress((b"\0"+b"\x45\x99\xaf"*8)*8))+chunk(b"IEND",b""))
    prefix = "/"+os.urandom(12).hex()+"/"
    seen = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a): pass
        def do_GET(self):
            if self.client_address[0] != addr or not self.path.startswith(prefix):
                self.send_error(404)
                return
            n = self.path[len(prefix):].split("?")[0]
            if n not in files:
                self.send_error(404)
                return
            seen.append(n)
            data,mime=files[n]
            self.send_response(200)
            self.send_header("Content-Type",mime)
            self.send_header("Content-Length",str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    real=music_player._command
    def muted(*args):
        args = ["--ao=null" if x=="--ao=alsa" else x for x in real(*args)
                if not x.startswith("--audio-device=")]
        assert [x for x in args if x.startswith("--ao=")]==["--ao=null"]
        return args
    with contextlib.ExitStack() as stack:
        h=stack.enter_context(HTTPServer((addr,0),Handler))
        root=f"http://{addr}:{h.server_port}"+prefix
        code=b"""/**
 * @name Synthetic Fixture
 * @library ./index.json
 * @author Test
 * @version 1.0
 */
const {on,send,EVENT_NAMES:E,request}=lx;
on(E.request,async ({action,info})=>{
 if(action==='musicUrl')return 'ROOTtake.wav';
 if(action==='pic')return 'ROOTtile.png';
 return await new Promise((ok,fail)=>request('ROOTmeta.json',{},(e,r)=>e?fail(e):ok(r.body)));
});
send(E.inited,{sources:{local:{type:'music',actions:['lyric','pic','musicUrl'],qualitys:[]}}});
""".replace(b'ROOT',root.encode())
        files={"probe.js":(code,"application/javascript"),"take.wav":(sound.getvalue(),"audio/wav"),
               "index.json":(json.dumps({"tracks":[dict(title="Wave",artist="Sea",id=7,ext="wav")]}).encode(),"application/json"),
               "tile.png":(img,"image/png"),"meta.json":(b'{"lyric":"[00:00.00]SAMPLE"}',"application/json"),
               "test.m3u":(b"#EXTM3U\n#EXTINF:9,Sample - Voice\ntake.wav\n","audio/x-mpegurl")}
        threading.Thread(target=h.serve_forever,daemon=True).start()
        stack.callback(h.shutdown)
        reg=lx_store.Store(Path(stack.enter_context(tempfile.TemporaryDirectory()))/"items")
        for obj,attr,val in (
            (music_player,"_command",muted), (music_player,"_scan",lambda:()),
            (music_art,"enrich",lambda art,*a,**k:art),
            (cat,"saved",lambda:(cat.Entry("Missing","Probe"),)),
            (lx_personal,"Store",lambda:reg), (launcher.bt_audio,"alsa_config",lambda:"")):
            stack.enter_context(patch.object(obj,attr,val))
        a=SimpleNamespace(ip_text=addr,wg_ip_text="",volume=0,muted=True,song_adding=False,
                          music_open=True,song_offset=0)
        p=music_panel.Panel(a,slint)
        stack.callback(p.player.close,wait=True)
        p.sources=lx_panel.Manager(p,reg)
        def wait(fn):
            end=time.monotonic()+6
            while time.monotonic()<end:
                p.poll(time.monotonic())
                if fn():return
                time.sleep(.02)
            raise RuntimeError((a.src_mode,a.src_busy,p.player.snapshot().state,len(seen)))
        def click(cmd,n=0):
            p.action(cmd,n)
            wait(lambda:not a.src_busy)
        click("show")
        wait(lambda:a.song_online and not p.browser.ticket)
        click("catalog",1)
        assert a.song_lx
        click("src-open")
        click("src-online")
        wait(lambda:a.src_has_qr)
        p.phone(dict(action="type",text=root+"probe.js?token=dummy",enter=True))
        assert not seen and a.src_origin==addr
        click("src-check")
        assert seen==["probe.js"] and a.src_mode==4 and not reg.list()
        click("src-commit")
        assert not reg.active() and a.src_mode==5
        click("src-toggle")
        assert reg.active().platforms==("local",)
        click("src-row")
        files["probe.js"]=(b"not a script","application/javascript")
        click("src-update")
        assert reg.active().version=="1.0" and a.src_mode==5
        files["probe.js"]=(code.replace(b"1.0",b"1.1"),"application/javascript")
        click("src-update")
        assert a.src_mode==7 and reg.active().version=="1.0"
        click("src-confirm")
        assert reg.active().version=="1.1"
        click("src-back")
        click("src-back")
        print("QR, explicit script import, activation, rejection, manual update OK",flush=True)
        click("add")
        p.phone(dict(action="type",text=root+"test.m3u"))
        click("connect")
        wait(lambda:a.song_remote and not a.song_adding)
        assert seen==["probe.js"]*3+["test.m3u"]
        click("catalog",1)
        click("play",0)
        assert a.song_card and p.refs==(-1,)
        click("resolve")
        wait(lambda:a.song_scene and a.song_playing and getattr(a,"song_embedded",False) and a.song_lyric=="SAMPLE")
        assert seen[-3:]==["take.wav","meta.json","tile.png"]
        print("Private M3U, registered track match, silent playback, JSON and cover OK",flush=True)
        click("library")
        click("catalog",2)
        wait(lambda:not p.browser.ticket)
        # Keep both the deferred edition and the session's own direct link.
        assert a.song_hits==2 and seen[-1]=="index.json"
        n=len(seen)
        p.phone(dict(action="type",text="wave"))
        assert a.song_hits==1 and len(seen)==n
        click("play",0)
        wait(lambda:not a.song_scene and a.song_playing and a.song_lyric=="SAMPLE"
             and p.player.snapshot().position>0 and a.song_title=="Wave")
        click("scene")
        assert a.song_scene
        assert seen[n:]==["take.wav","meta.json","tile.png"]
        print("Single JS import, attached index, search, on-demand LX resolver, lyrics and cover OK",flush=True)
        click("library")
        click("src-open")
        click("src-row")
        click("src-delete")
        click("src-confirm")
        assert not reg.list() and lx_personal.active() is None
        # A plain musicUrl script on an explicitly authorized, isolated file
        # server needs no second catalog. All provider records are synthetic.
        files["folder.js"] = (b"""/*!
 * @name Personal Folder
 */
lx.on(lx.EVENT_NAMES.request, async ({action,info,source})=>{
 if (action !== 'musicUrl'||source !== 'kw'||info.musicInfo.meta.songId!==778) throw Error()
 return 'take.wav'
})
lx.send(lx.EVENT_NAMES.inited,{sources:{kw:{type:'music',actions:['musicUrl'],qualitys:['128k']}}})
""","application/javascript")
        click("src-online")
        p.phone(dict(action="type",text=root+"folder.js"))
        click("src-check")
        assert a.src_origin=="个人目录"
        click("src-commit")
        click("src-toggle")
        assert reg.active().folder
        click("src-back")
        wait(lambda:not p.browser.ticket)
        n = len(seen)
        p.search("Bench",False)
        click("scope",2)
        records = music_providers._rows("kw",json.dumps({"abslist":[
            dict(ARTIST="Probe",SONGNAME="Bench",MUSICRID="MUSIC_778",DURATION=9)
        ]}).encode())
        with patch.object(music_providers,"search",return_value=records):
            click("find")
            wait(lambda:not p.browser.ticket)
        assert len(seen)==n and p.browser.results[0].candidate
        start = time.monotonic()
        click("play")
        wait(lambda:not p.browser.ticket and a.song_playing and a.song_title=="Bench"
             and p.player.snapshot().position>0)
        assert seen[n:]==["take.wav"] and not a.song_scene
        print("Search to real QuickJS to silent WAV, no playlist, progress ms",
              round(1000*(time.monotonic()-start)),flush=True)
        click("src-open")
        click("src-row")
        click("src-delete")
        click("src-confirm")
        assert not reg.list() and lx_personal.active() is None
        click("src-back")
        click("stop")
        print("Temporary test store empty, stop OK",flush=True)

if __name__=="__main__":
    test()

