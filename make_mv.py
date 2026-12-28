"""Write silent, synthetic lyric packets in a fresh working directory."""
from music_masks import render_motion
from music_stage import _has_motion

def emit(target, layout, label, length=2200):
    data=render_motion(("","",label,"",""),0,length)
    if not _has_motion(data):
        raise ValueError(label)
    target.write(bytes([layout])+data)

lines=("月光落在海面上","星环转过半圈","纸飞机飞过窗台","远山升起第一缕雾","星星慢慢亮起来","灯塔又闪了两下","花瓣吹进了信封","倒带回到那天","扬帆去看海")


if __name__ == "__main__":
    with open("grid.dat","xb") as target:
        for i in range(36):
            emit(target,i,lines[i%9])
    with open("motion.dat","xb") as target:
        for i in (3,11,0,19,24,8):
            emit(target,i,lines[i%9],2200)
    with open("stress.dat","xb") as target:
        for label in ("海","看这里","岛上的傍晚","在小镇拐角处发现一个蓝色的邮筒","慢慢走过安静的海岸，风吹起白色的袖口我们继续航行","Tuesday morning by the sea","1 2 3 四五六七八九十"):
            for i in range(36):emit(target,i,label,750)
