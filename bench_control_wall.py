"""Run only on the isolated 2048x1536 Slint test desktop with the service stopped.

The test uses real touch events, the hardware wallpaper and an in-memory
mixer. No user preferences, Bluetooth connections or volume are modified.
"""
import os
import subprocess
import time
import traceback
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from bench_dock_wall import SUMMARY, address, report, meters, processes, probe_device
from desktop import Desktop
from window_controller import Controller


def main():
    import slint
    if not Path("./gestures").is_file() or probe_device() or processes()[0]:
        raise RuntimeError("require gestures and an idle KMS display")
    module=slint.load_file(str(Path("app.slint").resolve()), style="cupertino-dark")

    class Demo(module.SlintOS):
        @slint.callback
        def wm(self,command:str,argument:int):
            if command=="quick":
                Controller.command(SimpleNamespace(ui=self,ws=None),command,argument)

        @slint.callback
        def set_brightness(self,level:int):
            self.brightness=level
            levels.add(level)

        @slint.callback
        def set_volume(self,volume:int,muted:bool):
            self.volume=volume
            volumes.add(volume)

        @slint.callback
        def desktop_action(self,action:str):
            print('received desktop action',action,flush=True)
            if action=="pause":
                desk.action(self,action)

    levels,volumes=set(),set()
    ui=Demo()
    ui._state={"wallpaper":"anime"}
    ui.brightness,ui.volume=58,50
    ui.active_tab=-1
    desk=Desktop(ui,slint,None)
    if not desk.overlay:
        raise RuntimeError("require hardware video")
    # UI sampling remains on the event loop. Bound the lifetime of the probe
    # to the test display. Run controls with the Slint UI as their only target.
    current=None
    samples=[]
    def touch(*args):
        nonlocal current
        current=subprocess.Popen(["./gestures","--roi","1320","110","660","815",
                                  "--tail-ms","100",*map(str,args)],stdout=subprocess.DEVNULL)
        while current.poll() is None:
            yield
        assert current.returncode==0
        current=None

    def wait(dt):
        until=time.monotonic()+dt
        while time.monotonic()<until:
            yield

    def segment(name,dt,moving=True):
        ids=processes()
        counters=[meters(ids)]
        start=time.monotonic()
        yield from wait(dt)
        counters.append(meters(ids))
        end=time.monotonic()
        rows=[(t,v) for t,v in samples if start<=t<=end]
        report(name,start,end,rows,counters)
        changed=sum(x[1]!=y[1] for x,y in zip(rows,rows[1:]))
        assert all(v is not None for _,v in rows)
        assert (changed>(end-start)*24 if moving else changed==0), (name,changed)
        print("verified",name,"open",ui.quick_open,"active",desk.overlay.active,"brightness",ui.brightness,flush=True)

    def scenario():
        yield from wait(1.6)
        assert ui.plane_ready and ui.screen_w in (1137,1138,1139)
        yield from segment("idle",1.2)
        if os.getenv("CHECK_LEGACY")=="1":
            import legacy
            desk.poll=lambda w:legacy.Desktop.poll(desk,w)
            yield from touch("tap",1744,38,90)
            assert ui.quick_open
            yield from wait(.22)
            yield from segment("legacy-sound",1.5,False)
            ui.quick_open=False
            del desk.poll
            yield from wait(.35)
        for name,x in (("sound",1744),("sun",1825),("controls",1906)):
            yield from touch("tap",x,38,90)
            assert ui.quick_open, name
            yield from segment(name,1.5)
            if name!="controls":
                y=732 if name=="sound" else 585
                before=len(samples)
                yield from touch("drag",1640,y,1755,y,1150)
                marks=samples[before:]
                gaps=[b[0]-a[0] for a,b in zip(marks,marks[1:]) if a[1]!=b[1]]
                marks2=[marks[0][0]]+[b[0] for a,b in zip(marks,marks[1:]) if a[1]!=b[1]]+[marks[-1][0]]
                print(name,'slider changes',len(gaps),'longest observed hold ms',round(max(b-a for a,b in zip(marks2,marks2[1:]))*1000,1),flush=True)
                assert len(gaps)>55 and ui.quick_open
                if name=="sun":
                    assert len(levels)>8,levels
                    ui.brightness=58
                else:
                    assert len(volumes)>8,volumes
                    ui.volume=50
                ui.quick_open=False
        assert ui.quick_open and not ui.video_paused
        yield from touch("tap",1668,854,120)
        yield from wait(.3)
        assert ui.video_paused and not ui.quick_open,(ui.video_paused,ui.quick_open)
        yield from wait(.2)
        yield from segment("manual-pause",.8,False)
        ui.quick_open=True
        yield from wait(.25)
        yield from touch("tap",1668,854,120)
        yield from wait(.3)
        assert not ui.video_paused and not ui.quick_open
        yield from segment("resumed",1.4)
        if os.getenv('LONG_PANEL_TEST')=='1':
            ui.quick_open=True
            yield from segment('controls-held',30.4)
            assert ui.quick_open and not ui.video_paused
        print("PASS volume_steps",len(volumes),"brightness_steps",len(levels),flush=True)

    case=scenario()
    def tick():
        try:
            desk.poll(ui)
            if not desk.overlay:raise RuntimeError("hardware path lost")
            samples.append((time.monotonic(),address(SUMMARY.read_bytes())))
            next(case)
            return
        except StopIteration:
            status=0
        except BaseException:
            traceback.print_exc()
            status=1
        if current and current.poll() is None:
            current.terminate()
            current.wait(timeout=1)
        desk.close()
        os._exit(status)

    timer=slint.Timer()
    timer.start(slint.TimerMode.Repeated,timedelta(milliseconds=12),tick)
    ui.run()
    return 1

if __name__=="__main__":
    raise SystemExit(main())
