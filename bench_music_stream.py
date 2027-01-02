"""Progressive playback acceptance test for the RK3528. Only synthetic silence.

Run with .venv/bin/python -B bench_music_stream.py [--mp3]. The HTTP response
is simulated, but the actual restricted mpv process must advance, seek, stop
and exit. Neither network access nor audio hardware is used.
"""
import argparse
import contextlib
import io
import os
import subprocess
import threading
import time
from unittest.mock import patch
import wave

import launcher
import lx_personal
import music_art
import music_catalog
import music_library as lib
import music_player as music


def silence(ext):
    sample = io.BytesIO()
    with wave.open(sample,"wb") as w:
        w.setparams((2, 2, 44100, 0, "NONE", "NONE"))
        for _ in range(12):
            w.writeframesraw(bytes(176400))
    if ext == "wav":
        return sample.getvalue()
    # ID3 lengths must be backpatched. A pipe leaves a zero-length tag
    # when the encoder appends a picture and breaks progressive detection.
    with os.fdopen(os.memfd_create("silent-tagged",os.MFD_CLOEXEC),"w+b") as output:
        subprocess.run(["/usr/bin/ffmpeg","-nostdin","-v","error","-f","wav","-i","pipe:0",
                        "-f","lavfi","-i","color=teal:s=120x120:d=0.04","-map","0:a","-map","1:v",
                        "-c:v","png","-threads:v","1","-disposition:v","attached_pic",
                        "-metadata","lyrics=[00:01.25]Timed sample","-b:a","320k",
                        "-f","mp3","-y",f"/proc/self/fd/{output.fileno()}"],
                       input=sample.getvalue(),pass_fds=(output.fileno(),),timeout=10,check=True)
        return output.read()


def measure(ext):
    data = silence(ext)
    requests = []
    original = music._command

    def muted(*args):
        cmd = ["--ao=null" if x == "--ao=alsa" else x for x in original(*args)
               if not x.startswith("--audio-device=")]
        if [x for x in cmd if x.startswith("--ao=")] != ["--ao=null"]:
            raise RuntimeError("Refusing real audio output")
        return cmd

    class Response:
        status = 200
        sent = 0

        def getheader(self, name, default=None):
            return {"Content-Type":"audio/"+ext,"Content-Length":str(len(data))}.get(name,default)

        def read1(self, n):
            n = min(n, 16384)
            block = data[self.sent:self.sent+n]
            time.sleep(2.8*len(block)/len(data))
            self.sent += len(block)
            return block

    @contextlib.contextmanager
    def fake(*args):
        r = Response()
        requests.append(r)
        yield r, "192.168.5.7"

    with contextlib.ExitStack() as stack:
        for obj, name, method in (
            (lib,"_response",fake), (music,"_command",muted),
            (launcher.bt_audio,"alsa_config",lambda: ""),
            (music_art,"enrich",lambda a,*args,**kwargs:a),
            (lx_personal,"active",lambda:None), (music_catalog,"saved",lambda:())):
            stack.enter_context(patch.object(obj,name,method))
        player = music.MusicPlayer(0,True)
        stack.callback(player.close,wait=True)

        def wait(check, timeout=7):
            limit = time.monotonic()+timeout
            while time.monotonic()<limit:
                s = player.snapshot()
                if s.state=="error":
                    raise RuntimeError(s.error)
                if check(s):
                    return s
                time.sleep(.02)
            raise RuntimeError((s.state,s.position,s.duration))

        player.connect("http://192.168.5.7/silence."+ext)
        wait(lambda s: not s.scanning and s.remote)
        assert not requests
        start = time.monotonic()
        player.play(0)
        s = wait(lambda s:s.state=="playing" and s.position>0)
        before = requests[0].sent
        print(ext,"first progress ms",round(1000*(time.monotonic()-start)),
              "received %",round(100*before/len(data),1),"duration",s.duration,flush=True)
        assert len(requests)==1 and before<len(data) and 11<s.duration<13
        if ext=="mp3":
            s = wait(lambda s: s.art and s.art.cover and s.art.lyrics)
            before = requests[0].sent
            print("MP3 tags before EOF ms",round(1000*(time.monotonic()-start)),
                  "received %",round(100*before/len(data),1),flush=True)
            assert before<len(data) and len(s.art.cover)==music_art.SIZE**2*3
            assert s.art.lyrics==((1.25,"Timed sample"),)
        player.seek(7.)
        wait(lambda s:s.state=="playing" and 6.8<=s.position<9 and s.art)
        print(ext,"seek complete ms",round(1000*(time.monotonic()-start)),
              "requests",len(requests),flush=True)
        assert len(requests)==1
        player.stop()
        wait(lambda s:not player._decoding and not player._extracting)
        time.sleep(.15)
        def resources():
            return len(os.listdir("/proc/self/fd")),threading.active_count()
        baseline = resources()
        for i in range(4):
            player.play(0)
            wait(lambda s:s.state=="playing")
            assert requests[-1].sent<len(data)
            player.stop()
            wait(lambda s:not player._decoding and not player._extracting)
        time.sleep(.2)
        print(ext,"fd/threads before and after 4 cancellations",baseline,resources(),flush=True)
        assert baseline==resources() and len(requests)==5


if __name__=="__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mp3",action="store_true")
    args = p.parse_args()
    measure("wav")
    if args.mp3:
        measure("mp3")

