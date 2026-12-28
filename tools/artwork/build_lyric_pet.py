"""Build the small silent lyric sprite sheet from the user's dsh-pet checkout.

Run on Linux with ffmpeg/libvpx-vp9 and libzstd. No playback URLs, frame
decoding or filesystem polling during song playback. See docs/THIRD_PARTY.md for credits.
"""
import argparse
import ctypes as c
import os
from pathlib import Path
import subprocess

# A distinct small expression for every landing. Adjacent poses deliberately
# alternate gaze, gesture and activity. Each centre refers to the 24 fps clip.
POSES = (
    ("悠闲哼歌", 72),
    ("点击回应-元气挥手", 89),
    ("点击回应-挠痒咯咯笑", 91),
    ("工作状态-思考冒泡", 92),
    ("点击回应-开心跃动", 93),
    ("小提琴演奏", 111),
    ("可爱宅舞", 54),
    ("期待开饭", 55),
    ("超大伸懒腰", 120),
    ("原地漂浮踏步", 106),
    ("轻快摇摆舞", 142),
    ("蓝鲸现世", 84),
    ("工作状态-雀跃庆祝", 97),
    ("女仆屈膝礼仪", 105),
    ("点击回应-害羞惊讶", 112),
    ("吹笛子", 53),
    ("点击回应-挠痒咯咯笑", 187),
    ("点击回应-傲娇生气", 139),
    ("被吓一跳", 66),
    ("可爱宅舞", 147),
    ("鲸鱼吐泡泡特效", 74),
    ("优雅女仆舞", 162),
    ("碎碎念-发呆碎碎念", 184),
    ("撸猫", 64),
)
EDGE, COUNT = 80, 8

def build(root, out):
    samples = bytearray()
    for title, centre in POSES:
        first=centre-7
        filters=(f"select=between(n\\,{first}\\,{first+14})*not(mod(n-{first}\\,2)),"
                 "crop=320:320:160:30,format=gbrap,premultiply=inplace=1,"
                 "scale=80:80:flags=lanczos,format=bgra")
        command=["ffmpeg","-hide_banner","-loglevel","error","-nostdin","-threads","2",
                 "-filter_threads","1","-c:v","libvpx-vp9","-protocol_whitelist","pipe",
                 "-f","matroska","-i","pipe:0","-an","-sn","-dn","-vf",filters,
                 "-fps_mode","passthrough","-threads","1","-frames:v",str(COUNT),"-f","rawvideo","pipe:1"]
        if os.getuid()==0:
            command=["unshare","--net","--","setpriv","--reuid=nobody","--regid=nogroup",
                     "--clear-groups","--bounding-set=-all","--no-new-privs","--"]+command
        with (root/(title+".webm")).open("rb") as f:
            data=subprocess.check_output(command,stdin=f,timeout=25)
        if len(data)!=COUNT*EDGE*EDGE*4 or min(data[3::4])>8 or max(data[3::4])<240:
            raise ValueError("missing frames or alpha: "+title)
        samples.extend(data)
    lib=c.CDLL("libzstd.so.1")
    compress=lib.ZSTD_compress
    compress.argtypes=[c.c_void_p,c.c_size_t,c.c_void_p,c.c_size_t,c.c_int]
    compress.restype=c.c_size_t
    packed=c.create_string_buffer(len(samples))
    n=compress(packed,len(packed),bytes(samples),len(samples),7)
    if n>=len(samples):
        raise RuntimeError("packing failed")
    with out.open("xb") as f:
        f.write(packed.raw[:n])
    print("poses",len(POSES),"raw",len(samples),"packed",n)

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    parser.add_argument("output",type=Path)
    args=parser.parse_args()
    build(args.directory,args.output)
