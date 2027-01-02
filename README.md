# SlintMac OS

> **2027-01-02 · 电视浏览器存档** 本分支保存移除浏览器前的 RK3528 开发版。源码按设备目录平铺，包含电视与触控屏适配、原生音视频、WebKitGTK 浏览器、硬解与显示合成代码。恢复浏览器前先看[构建说明](#先在普通电脑上验证)、[安全说明](SECURITY.md)和[源码清单](PUBLIC_FILES.txt)。个人资料、配对信息、预编译依赖和媒体需单独保管。正式发布版见 [main](https://github.com/qiushuibaicheng/SlintMac-OS)。

在 Rockchip RK3528 上运行的触控桌面与音视频引擎。项目使用现有的 Linux 内核、板卡驱动和 Armbian 用户空间。当前交付范围是桌面源码，镜像、引导程序和刷机工具由具体板卡项目提供。

## 先在普通电脑上验证

建议使用 Python 3.12。第一条命令无需安装 Python 第三方包，会将 [候选文件清单](PUBLIC_FILES.txt) 中的文件复制到临时空目录，运行单元测试，退出时清理。部分测试在本机回环地址开临时端口。硬件专用测试会按条件跳过。

```sh
python -B source_check.py --test
```

如已有匹配的 Slint Python 环境，可以加 `--ui` 编译窗口定义。这个步骤不会启动桌面服务、接管显示或打开窗口。

```sh
python -B source_check.py --ui
```

两种检查可以合并为 `python -B source_check.py --test --ui`。在 Linux 上完整验证中文歌词渲染还需要 Cairo、Pango 和 Noto CJK 字体。测试不需要真实账号、音乐、动漫壁纸或角色包。

安装 Pillow 和 cryptography 后可追加 `--linkpad`，在同一份临时源码中测试电脑发现、模拟授权、触控与键盘。此项缺依赖会报错。单独的 `--test` 使用标准库模式，会跳过依赖这两个包的测试。

## 如何阅读源码

| 目标 | 入口 | 运行时约束 |
| --- | --- | --- |
| 桌面和触控 | [launcher.py](launcher.py)、[main.py](main.py)、[app.slint](app.slint)、[desktop.py](desktop.py) | 主线程处理交互。网络、解码和大块像素处理在后台进行 |
| 窗口与 Dock | [window_controller.py](window_controller.py)、[window_motion.py](window_motion.py)、[rkfx.h](rkfx.h) | Python 传动作参数，硬件路径在设备侧合成 |
| 视频播放 | [rkplay.c](rkplay.c)、[rkdisplay.c](rkdisplay.c)、[rksound.c](rksound.c) | 检查 MPP、DMA-BUF、显示图层和音频路由 |
| 网页 | [浏览器](browser.py)、[显示会话](browser_session.py)、[板卡能力](browser_media.py)、[解码后端](browser_engine.py) | WebKitGTK 负责网页，按硬件、解码器和输出模式确定选流策略 |
| 壁纸 | [hardware_wall.py](hardware_wall.py)、[video_wall.py](video_wall.py)、[rkstage.c](rkstage.c) | 仅受信任的预置视频可走专用图层。个人视频使用低权限路径 |
| 音乐与歌词 | [music_panel.py](music_panel.py)、[music_player.py](music_player.py)、[music_masks.py](music_masks.py)、[rkmovie.h](rkmovie.h) | 字形提前栅格化，动画按播放时间绘制。支持无角色的离屏测试 |
| 手机输入与收件 | [phone_kb_server.py](phone_kb_server.py)、[inbox.py](inbox.py)、[net_profile.py](net_profile.py) | 使用前阅读[网络与数据边界](SECURITY.md) |
| 电脑远控 | [computer.slint](computer.slint)、[linkpad_bridge.py](linkpad_bridge.py)、[linkpad_session.py](linkpad_session.py)、[rklink.c](rklink.c) | 盒子主动连接已配置的 WireGuard 电脑。Windows 主机程序需另备 |

全新安装默认使用静态「海岸」，公开版自带[远岬](assets/horizon.svg)。即使安装了额外的视频包，也只在主动选择后启用。已有设置继续生效。缺少预置视频时隐藏对应卡片，仍可从收件箱选本地视频。静态和自选视频使用独立的 `rkcomp`。预置硬解视频使用 `rkstage`。两者共用同一套硬件合成、窗口过渡、Dock 和音乐绘制代码，同时只有一个进程控制显示。

## 参考设备与环境

开发参考机使用 RK3528、ARM64、2 GB 内存、Armbian Noble、6.1 系列 Rockchip 内核和 2048 × 1536 的 60 Hz 触控屏。硬件路径依赖板卡的显示、解码和触控驱动。其他型号需要重新验证显示图层、输入设备、分辨率和权限。

建议在目标机单独创建 Python 环境。以下操作只安装 Python 依赖，不注册服务。

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -B source_check.py --ui
.venv/bin/python -I -B check_device.py
```

[设备检查](check_device.py)仅读取平台信息和文件元数据。退出码 0 表示参考硬件、账户和 Python 包符合，1 表示这些条件存在差异，2 表示当前平台不是 Linux。可选功能单独列出。它不会读取配对记录或向外部发送报告。

- 显示依赖 `/dev/fb0`、`/dev/dri/card0`。参考配置在 2048 × 1536、32 bpp 下优先使用 LinuxFB，默认缩放为 1.8。
- 媒体使用 FFmpeg、ffprobe、mpv、ALSA。Rockchip 硬解依赖 `/dev/mpp_service` 和 DMA heap。蓝牙使用 BlueZ、BlueALSA 及其 ALSA 插件、Python D-Bus、rfkill、bluetoothctl。音量控制可用 amixer 或 pactl。
- 网络和扫码使用 ip、nmcli、ping、qrencode。可选脚本功能依赖隔离的 QuickJS 运行时、unshare 和 setpriv。未提供第三方音源配置。
- 参考安装目录为 `/opt/slint_os`，启动入口是此目录的 `.venv/bin/python launcher.py`。启动器会接管显示、处理交接文件和管理子进程。低权限任务使用本机账户 `mac`、audio/video/render 组以及 `/home/mac/Downloads/Inbox`。本项目尚无通用安装器，请先核对[安全说明](SECURITY.md)。

## 在 ARM64 Linux 构建合成器

只用静态壁纸也能使用硬件动画。先准备 GCC、OpenMP、libdrm 开发头文件、libzstd、GdkPixbuf 和 SVG 加载器。单独构建不需要 FFmpeg、MPP、视频文件或网络。下面的命令生成新程序，随后在内存中验证纯黑像素、窗口移开后的背景、收束和软件视频传递。测试不会打开显示设备。

```sh
bash build_rkcomp.sh ./rkcomp
gcc -O2 -fopenmp -pthread -I/usr/include/libdrm -ffunction-sections -fdata-sections \
    test_rkcomp.c -Wl,--gc-sections -ldrm -lm -o ./test_rkcomp
OMP_WAIT_POLICY=PASSIVE ./test_rkcomp
```

部署时将 `rkcomp` 放在应用根目录，保留 `assets/horizon.png`、`assets/horizon.svg`、`assets/dock.rgba` 和 `lyric-scenes.zst`，可执行程序与素材应由 root 持有且禁止组和其他用户写入。没有硬件显示条件时保留 Slint 桌面和软件亮度。可用 `SLINT_NO_FX=1` 临时关闭硬件动画进行定位。

Slint 和硬件合成器按相同顺序选择壁纸。优先使用设备自己的 `coast.png`，其次加载已按屏幕原生分辨率 2048 × 1536 栅格化的 `horizon.png`，最后回退到 `horizon.svg`。只保留 SVG 会增加软件重绘成本。修改矢量图后在开发机执行以下命令，生成器只写入公开的 PNG。单独运行最后一条可检查两者一致性。

```sh
npm --prefix lyric-mv-tools ci --ignore-scripts
node lyric-mv-tools/build_horizon.cjs
node lyric-mv-tools/build_horizon.cjs --check
```

### 合成器验证

先确认最终画面再测帧率。[硬件亮度回归测试](test_rkcomp_kms.c)需要参考板的显示写回支持。测试短暂显示灰色图案，只在内存检查合成像素。先安排异常退出自动恢复桌面并停止正式显示服务，确保没有并发的显示控制者。下列命令会独占显示。

```sh
gcc -O2 -fopenmp -pthread -I/usr/include/libdrm -ffunction-sections -fdata-sections \
    -DRKGRAB_CHECK test_rkcomp_kms.c rkgrab.c -Wl,--gc-sections -ldrm -lm -o ./test_rkcomp_kms
timeout -k 1 9 ./test_rkcomp_kms --exclusive
```

基准灰度 120，亮度 58%、20%、100%、58% 应分别得到 81、45、120、81（每通道容差 3）。临时 ARGB 覆盖与归还后也应得到 81。结束时检查主平面仍活动、Writeback 的 `crtc=(null)`，再恢复正式服务。若底图正常但回读为零，检查仅有两层时遮光层是否使用 AR24。XR24 在参考板上会使整屏变黑，即使亮度参数、帧率和原图完全正常。

[窗口与 Dock 触控基准](bench_compositor.py)会注入真实触控，需独占显示、暂停正式服务、设置退出恢复并在隔离的测试目录使用。两种壁纸的操作序列相同。用 [后台静音播放器](bench_music_soak.py) 的 `--background` 模式测试并发。用 [沉浸播放基准](bench_listening.py) 的 `--kms --decoder --wall coast` 或 `--wall anime` 测试带封面和同步歌词的静音样本。应用界面的重画次数与合成器提交次数要分别报告。

验证启动与收放动画时，给 `bench_compositor.py coast` 和 `bench_compositor.py anime` 分别追加 `--check-launch`。增加 `--cold` 会跳过首轮 Dock 预热，直接模拟 86 毫秒点按，单独验证首次打开。基准在空桌面点击启动台，检查 `op=10` 从图标过渡到真实窗口的首次提交编号 `content_step`。值为 0 表示没有接到应用画面，不能只凭缩放卡片的提交频率验收。用 `op=1` 和 `op=2` 分别核对收起、还原。快速连点会中断过渡，减少动态效果时允许直接显示。

硬件计数器记录相邻显示提交经过的刷新周期。窗口日志中 `full_ms` 计入开场和主体之间的交接，`full_late` 统计额外经过的刷新周期，`full_gap` 是最大间隔。首次响应、帧间隔和应用内容加载时间是三个不同指标。手指停住、暂停音乐、画面静止时合成器允许休眠。

## 可选的硬件视频引擎

使用 Bash、GCC、OpenMP、libdrm 开发头文件、libzstd、libasound、dpkg-deb 和 tar。在独立的非特权构建目录运行。脚本核对输入的 SHA-256，解包私有库，不会安装系统包。参考输入为 [Jellyfin FFmpeg 8.1.3-2 Noble ARM64 包](https://github.com/jellyfin/jellyfin-ffmpeg/releases/download/v8.1.3-2/jellyfin-ffmpeg8_8.1.3-2-noble_arm64.deb)和[同一标签的源码压缩包](https://codeload.github.com/jellyfin/jellyfin-ffmpeg/tar.gz/refs/tags/v8.1.3-2)。

在源码目录执行以下命令，将 `deb` 和 `tgz` 改为已核验的本地文件路径，输出目录需尚不存在。

```sh
deb="$HOME/Downloads/jellyfin-ffmpeg8_8.1.3-2-noble_arm64.deb"
tgz="$HOME/Downloads/jellyfin-ffmpeg-8.1.3-2.tar.gz"
out="$PWD/build"
bash build_rkstage.sh "$deb" "$tgz" "$out"
bash build_rkplay.sh "$tgz" "$out/rk-lib" "$out/rkplay"
```

产物为 `rkstage`、`rkplay`、`music_tint.so` 和 `rk-lib/`。检查 `resolved.txt` 与播放器实际链接的库，特别是 `libswresample.so.6`。部署还需让受信任的 `rkplay_session.sh` 可执行。编译完成后请先用隔离测试机检查显示和声音，再考虑安装为服务。

## 电视与蓝牙键鼠

启动器每次接管桌面都重新读取 HDMI-A-1 的活动逐行模式。读不到活动模式时，使用已连接设备的首选逐行模式。服务保留通用的 `SLINT_BACKEND=linuxkms`，切换屏幕后可以重启桌面服务重新检测。先移除仅为调试电视设置的强制后端和缩放覆盖。

| HDMI 输出 | 默认缩放 | 逻辑桌面 |
|---|---:|---|
| SingWon 2048 × 1536 | 1.8 | 沿用原触控布局 |
| 1360 × 768 | 1.0 | 1360 × 768 |
| 1280 × 720 | 1.0 | 1280 × 720 |
| 1920 × 1080 | 1.25 | 1536 × 864 |

参考板可能在切屏后仍保留 2048 × 1536 的虚拟显存。电视端只有在 60 Hz、主平面由 fbcon 独占、格式与行距都匹配时才使用 LinuxFB。必要时先测试并临时修改可见宽高，退出桌面时恢复。原屏也会核对实际可见宽高和偏移。电视不会启动专用于 2K 的窗口合成器。

* 在上一节的构建目录准备好后，执行 `bash build_rktv.sh "$tgz" "$out/rk-lib" "$out/rktv"`。把 `rktv` 和重新构建的 `rkplay` 放到应用根目录，保留原来的 `rkstage` 和 `rkcomp`。电视的硬解壁纸只读取受信任的内置素材。全屏播放仍使用低权限播放器。
* 可选用本项目 v0.2.1 ARM64 发布包中经过校验的 `build/pointer/slint/`，安装为应用根目录下的 `tv-pointer/slint/`。只让电视 LinuxFB 子进程加载它，保留虚拟环境原件。高频相对移动合并更新，按键、点击以及触控单独处理。设置 `SLINT_STOCK_INPUT=1` 可跳过该版本。
* 需要排查黑屏时，在服务已创建运行目录后执行 `touch /run/slint-os/no-tv-fb` 并重启桌面服务，电视将使用 DRM 和软件壁纸。删除该标记并重启服务可重新检测。仅排查壁纸时可用 `SLINT_WALL_SOFTWARE=1`。自动启动失败时依次尝试原版 LinuxFB、Skia 软件 DRM 和 FemtoVG。

桌面用左右方向键或 Tab 选 Dock，Enter 打开，Esc 返回。哔哩哔哩搜索框支持 Ctrl+空格切换中英文、数字选词和 Enter 搜索。视频列表用滚轮或上下键翻页。

* 哔哩哔哩会按列表顺序自动连播。已登录时从平台实际提供的 SDR 画质中选流，原生播放器支持最高 2560 × 1440 的 H.264 和 H.265 视频。优先流畅度，有 1080p60 和 1440p30 时选前者。TCL 仍输出 1360 × 768p60，视频由盒子硬件缩放。换回原触屏仍使用 2048 × 1536。
* 下一条视频的预加载连接中断时，播放器会尝试从断点续传。若已开始播放的双路视频持续读不到数据，会跳到列表下一条。没有下一条时返回列表。耳机掉线时不会自动切到扬声器。
* 桌面菜单和启动台都有独立的「影视厅」。可浏览央视网电视剧、电影、纪录片、动画片。按 S 搜索片名，支持拼音和手机输入，搜索跨分类。方向键选择，Enter 选集或播放，滚轮或 PageUp、PageDown 翻页，Q 扫码查看央视网原页，Esc 返回。电影栏目也包括短片、预告与访谈。只尝试公开、非试看、无加密的 HTTPS 点播，实际清晰度和可播范围由平台决定。
* 原生连续播放器中，单击左键、空格或 Enter 暂停和继续。移动鼠标或按 I 显示时间，按住左键横拖预览，松手定位。左右键各跳 10 秒，上下键或滚轮切换，右键或 Esc 返回。触控屏从底部 16% 区域点击或横拖定位。视频必须提供时长并支持定位。旧版单片和 mpv 兼容播放保留点击或按键返回。编译 rkplay 需要 libcairo.so.2。
* 点右上角扬声器打开控制中心，可选电视扬声器或已配对的蓝牙音频设备。首次配对在「系统设置 → 音量与蓝牙」中完成。耳机掉线会保持静音，主动选电视才恢复外放。选好后可按「测试音」，音量为零、静音或音乐播放器正占用设备时不会响。电视本机仍需选择内置扬声器并打开音量。
* 音乐中点封面进入沉浸播放。有时间码的歌曲可在右侧切换「队列」「歌词」「MV」。电视的 rktv 需要 OpenMP、libzstd.so.1、music_tint.so 和内置歌词场景资源。电视只接收音乐消息，不启用原屏的窗口特效。详见[歌词 MV](LYRIC_MV.md)。

排查指针卡顿时分开记录 evdev 到达间隔和界面重绘。先在隔离目录启动测试桌面，确保正式服务已停并安排自动恢复，再运行 `python3 -B bench_tv_pointer.py --run`。它只注入约 5 秒的 125 Hz 相对位移。对同一页面、壁纸和亮度，用真实遥控器复测。若模拟输入可达 60 次重绘而蓝牙移动成批到达，先检查无线链路。验证合成画面需要查看显示写回，单读 fb0 看不到 NV12 层。

## 电视浏览器

电视 Dock 最右侧、桌面菜单和启动台都可以打开浏览器。原触屏保留原有 Dock。启动时交还桌面显示资源，退出后重新进入桌面。鼠标右键显示网页菜单，ESP32 上单独的返回键用于后退。主页键或 F12 退出浏览器。需要切换扬声器时，先在桌面控制中心选择输出，再进浏览器。初始音量和静音沿用桌面状态。

| 操作 | 入口 |
| --- | --- |
| 输入网址或搜索 | Ctrl+L 后输入，Ctrl+空格切换拼音。起始页和地址栏默认用百度搜索 |
| 收藏、收藏列表、历史 | Ctrl+D、Ctrl+B、Ctrl+H。起始页显示最近六个收藏。历史最多 300 条 |
| 后退、前进、起始页 | Alt+左、Alt+右、Alt+Home |
| 全屏与还原 | F11、Esc。Ctrl 加减号缩放，Ctrl+0 复位 |
| 网页视频 | 点击工具栏倍速，可播停、前后 10 秒、选择 0.5 至 2.5 倍速。有可定位时间轴时支持拖动。字幕、弹幕继续使用网站控件 |
| 电视全屏直出 | F11 或网页全屏，播放约 2 秒后尝试启用。支持独立光标时，移动鼠标不打断直出。在画面上沿或下沿停一下显示控件。F9 切换直出，当前会话有效 |
| 兼容播放 | 仅在启用选流保护的网页上显示。点顶部倍速菜单中的「启用兼容播放并刷新本页」，或按 F7 后按 F5。再次切换恢复硬解优先 |
| 帧率诊断 | F8 可查看进度、缓冲、网页响应、硬解与最近一次直出帧率。网页帧率按总帧增量扣除丢帧估算。窗口播放时会提示网页合成，小内存电视还显示系统可用内存。再按 F8 关闭面板，静置后恢复直出 |

RK3528 在已验证的电视模式上成功启用 MPP 后，会在网页查询播放能力前要求 AV1 具备硬解支持。提供多种编码的网站可据此改选 H.264 或 HEVC。该设置适用于各网站，和 F9 控制的全屏显示相互独立。网站仍决定最终片源，直链、特殊播放器和只提供 AV1 的站点可能需要兼容播放。兼容设置仅在当前顶层网页的协议、主机和端口不变时有效，退出浏览器后清除。F7 不自动刷新，以免丢失表单内容。

在 B 站也可选齿轮 → 更多播放设置 → 播放策略 → AVC，通常要到下一次选流才生效。网站自身记住的偏好由浏览器资料共享。2048 × 1536 小屏不会启用电视选流保护或专用 AV1 插件。

浏览器用系统 Python 3、PyGObject、python3-xlib、GTK 3、WebKitGTK 4.1、Xorg modesetting、xinit、xauth、xrandr、xset、Openbox、dbus-run-session、Fcitx 5 拼音、GTK 输入模块与中文字体。另需 unshare、setpriv、bubblewrap、xdg-dbus-proxy。参考板用 Ubuntu Noble 的 `gir1.2-webkit2-4.1`、`gir1.2-javascriptcoregtk-4.1`、`libyuv0`、GStreamer 的 base、good、bad、libav、alsa 和 x 插件。

在 ARM64 构建机准备 GStreamer 1.20 以上、`libgstreamer1.0-dev`、`libgstreamer-plugins-base1.0-dev`、系统 `libavcodec-dev` 与 `libavutil-dev`。先按上文构建并部署对应的 `rk-lib`。解码进程链接的目录会写入 RPATH，必须与目标机一致。保持插件链接系统 FFmpeg，独立解码进程链接私有库。不要全局设置编解码插件路径或覆盖系统共享库。

```bash
mkdir -p "$out/gst-slint"
bash build_gstslintmpp.sh "$out/gst-slint/libgstslintmpp.so"
bash build_slint_codec.sh "$tgz" /opt/slint_os/rk-lib "$out/slint_codec"
GST_PLUGIN_PATH_1_0="$out/gst-slint" gst-inspect-1.0 slintmpp
python3 -B -m unittest discover -p 'test_browser*.py'
```

将 `gst-slint/libgstslintmpp.so`、`slint_codec` 按相同层级放到应用根目录，脚本、二进制和依赖库均由管理员持有。插件只用于浏览器。无设备时使用发行版解码路径。实际支持依赖驱动、编码档次及网页播放器。登录、版权保护和站点授权仍由平台决定。浏览器没有内置 Widevine。

可选的 AV1 软件解码插件需要 `libdav1d-dev`，运行时使用发行版的 libdav1d。用 `bash build_gstslintdav1d.sh "$out/gst-tv/libgstslintdav1d.so"` 构建，保留单独的 `gst-tv/` 目录。插件处理 AV1 Main 4:2:0 的 8/10 位输入，上限为 2560 × 1440 像素总量，实际速度受片源与网页合成限制。缺少插件时，兼容播放仍可使用系统解码器。

新增板卡时，先核对设备树 compatible 的完整值。复用已有硬件后端时在 [PROFILES](browser_media.py) 单独描述验证过的解码、显示、缩放和软件瓶颈。新解码接口在 [DECODERS](browser_engine.py) 注册私有插件、工厂和启动函数。设备授权和显示控制要各自验证。可参照 [跨厂商测试](test_browser_engine.py) 检查新硬件支持 AV1 时不加载旧芯片的备用插件。未知设备沿用系统解码器。

普通会话读取 XRandR 的实际输出。单 HDMI 在已验证分辨率上可用屏幕声明的约 60 Hz 逐行时序，已有高刷不降频。未验证分辨率和多屏只观察，不写自定义时序。浏览器在 2048 × 1536 下采用 GTK 两倍缩放，Slint 桌面的 1.8 倍设置独立保留。仅 1280 × 720 和 1360 × 768 输出会对符合条件的 1080p 及以上 16:9 视频先缩至 720p，再交给网页合成。MPP 硬解的 9:16 竖屏视频从 720 × 1280 起可缩至 432 × 768。网站读到的固有视频尺寸可能较小，F8 仍显示源尺寸。

对物理内存不超过 2 GiB 的已适配电视，[内存管理](browser_memory.py)减少资源缓存、关闭整页后退缓存，沿用 WebKit 默认内存检查周期。网页进程的回收基准取 WebKit 默认值与 2048 MiB 中较小者，保守与严格回收阈值分别为 40% 和 50%。避免对带缩略图的播放页每 5 秒触发一次密集回收。返回旧页面时可能需要重新加载。压力阈值触发回收，没有强制终止网页，也不会定期刷新、清历史或清登录状态。网页自己长期持有的对象仍可能占用内存。静音和蓝牙输出不可用时用 GStreamer 的 fakeaudiosink 保持时钟，镜像需包含该插件。

在 RK3528 的电视硬件合成会话内，[硬解服务](slint_codec.c)保留常规两路，额外允许一路像素总数不超过 1280 × 720 的视频，供网页同时保留前一条、当前和预加载内容。额外一路启动时须有至少 512 MiB 系统可用内存，不能读取余量时保留软件回退。这个检查只在额外一路打开时执行。原屏继续使用两路。

### 可选的电视硬件合成

编译 `slint_codec` 还需 `libdrm-dev`。参考板将发行版中与 Xorg ABI 匹配的 `xserver-xorg-video-fbdev` 包解包，把其中 `usr/lib/xorg/modules/drivers/fbdev_drv.so` 放入 `/opt/slint_os/web-xorg/drivers/`，保留包的版权文件。专用 [Xorg 配置](browser-fbdev.conf)和该目录须由管理员持有，系统默认驱动不变。构建脚本会同时编入[显示控制](webscan.c)和[图层操作](webplane.c)。

RK3528 使用原版 fbdev 启动时可能先熄屏，再在 `FBIOPAN_DISPLAY` 上等待 HDMI。TCL 实测该步约 5.2 秒。要启用快速启动，在匹配的 ARM64 构建机准备 Xorg 开发头文件、pixman、pciaccess、Python 3 和 GCC，使用发行版签名源中的 xf86-video-fbdev 0.5.0 原始归档构建专用模块。保留原包版权文件和旧模块备份。

```bash
mkdir -p "$out/web-xorg/drivers"
bash build_browser_fbdev.sh xserver-xorg-video-fbdev_0.5.0.orig.tar.gz "$out/web-xorg/drivers/fbdev_drv.so"
```

仅替换应用私有目录中的模块。构建脚本校验归档散列，额外的第三个参数可指定临时 sysroot 的 `usr/include`。专用配置中的 `KeepTVScanout` 仅对已校验的 Rockchip 真彩电视模式生效。检查 Xorg 日志有 `Keeping active TV scanout`，再确认搜索框可见及全屏视频的 NV12 硬件层。旧版模块忽略新增选项。需要排查时可临时关闭此选项，重开浏览器。

* 仅在确认 fbcon 独占主层并满足 1360 × 768、1280 × 720 或 1920 × 1080 逐行 60 Hz 时尝试。独立的 mac 进程再次核对 HDMI、实际时序、图层和格式。网页仍用原来的 WebKit 和 GStreamer，满足条件的单个 16:9 视频通过 DMA-BUF 送 VOP，避开网页的逐帧缩放及混合。亮度使用独立 AR24 图层。
* 直出期间硬件视频层会盖住弹幕、网页自绘字幕和浮层。移动中仅更新 AR24 光标，停在上下沿约 0.18 秒、点击、拖动或滚轮操作时交回网页。需要完整的网页悬停交互时按 F9。光标层不可用时保留移动即交回网页的行为。原生字幕轨显示中、多视频、非正常倍速、分辨率或播放时钟不合适时保留网页路径。跨域 iframe、定制播放器和受保护的流未保证兼容。
* 缺少驱动或启动前校验不通过会走原有 modesetting。要在下一次打开浏览器时强制使用原路径，创建 `/run/slint-os/no-browser-vop`，移除此标记后重新打开即可正常检测。退出浏览器前先撤掉视频，桌面重新接管显示。主层会话和小屏不依赖电视专用驱动。

## 熄屏与唤醒

顶部电源键、系统菜单和控制中心的「熄屏」使用同一入口。桌面交还显示后，启动器一次性将 32 位帧缓冲和行尾填充清零，保持 HDMI 有效信号，不循环刷黑帧。此时壁纸解码和桌面合成进程已退出。若帧缓冲无法使用，会回退到关闭 HDMI 再侦测的路径。

有触屏时优先等待新的触摸。没有触屏时同时监听可用的鼠标和键盘，包括分开的 ESP32 键鼠和网页触控板。点击或新按键唤醒，忽略移动、滚轮、松键和自动重复。没有可用输入时取消熄屏，所有输入断开时返回桌面。

参考屏的驱动板在断开 HDMI 时可能显示蓝色。软件黑画面能避免无信号蓝屏，无法确认独立供电的背光已关闭。验收时核对实际合成输出、唤醒后分辨率与图层，不能只看进程状态。接口约定见 [test_sessions.py](test_sessions.py)。

## 可选的 LinkPad 电脑远控

需要支持 `/box/discover` 与 `/box/request` 的 Windows LinkPad 主机，只有手机配对功能的版本无法自动发现。桌面主动请求连接，手机正在使用时显示占用。当前接收 H.264 画面与控制消息，电脑声音留在主机。连接退出后归还屏幕和触控，恢复原桌面。

「直接触控」默认优先使用 Windows 单指触控。触点开始就发送按下，同一批移动只发最后一个位置，抬手结束当前触点。页面的滑动、惯性和长按取决于电脑应用对触摸的支持。第二指加入时先取消 Windows 触点，避免把缩放手势变成远端拖动。需要精确操作鼠标时切换到「触控板」，本地硬件光标先跟随手指，停手后与电脑校准。旧主机、只读会话和触控不可用的情况均有独立处理，不会将失败的操作自动重放。

两端都支持新版「直接触控」时，盒子在手指下方画一个小圆环。圆环只确认盒子收到了触摸，电脑应用的实际反应要看返回的画面。中间位置允许丢弃过期数据，按下、定期位置、抬手、取消及文字走可靠通道。移动通道不可用时自动回到原通道，无需重新配对。

画面偶尔卡住时，先比较电脑采集、发送、盒子解码与实际显示帧数。只有视频包仍在到达、已经出过画面且至少 250 毫秒没有新解码帧时，接收端才主动请求新的关键帧，两次请求间隔至少两秒。调试统计中的 `refreshes` 是这类请求次数，不能推断恢复成功。合成测试还应分开记录本地圆环提交和电脑回显，避免把触点反馈当成应用响应。

工具栏最右是「滚轮」。把电脑指针移到要滚动的区域，沿外圈顺时针滑动向下，逆时针向上。可以连续转圈或中途反转。圆心留有防误触区域，手指滑出控件后抬手重试。完整画面和放大后，双指直接上下滑都能滚动电脑页面。

在想看清的区域双指张开，最多放大到 3 倍。捏合后不松手，直接移动即可平移。松手后想移动视野，可以双指横拖、斜拖，或先停约四分之一秒再朝任意方向拖。单指照常控制电脑。仅查看模式下放大后双指直接平移。捏回原大或点画质键左边的「还原」看全屏。打开键盘会保留视野，关闭键盘后可点「还原」。

双指同向上下移动时滚动页面，明显分开或靠拢时缩放。滚动和缩放一旦开始就会保持到抬手，切换动作前先松开两指。缩放和平移只调整盒子本地的硬件裁切范围，保留当前串流画质。需要切换画质时点工具栏的「流畅」「均衡」或「清晰」。硬件若不接受新的缩放范围，沿用最近可显示的区域，必要时恢复全景。

### 远控键盘

点「键盘」展开五行大键盘，点右下角「收起」恢复原画面。参考屏上，16:9 电脑画面从 2048 × 1152 等比缩到 1280 × 720，保留整个任务栏。键盘高 816 像素，字母触区为 168 × 134 像素。数字放在第一行。切换中英文、大小写时字母位置保持不变。缩放在盒子本地完成，电脑分辨率和串流编码尺寸不变。

右上角的月亮和太阳可以切换[浅色](docs/linkpad-keyboard-day.png)和[深色](docs/linkpad-keyboard-night.png)。同一次连接中，切换外观时保留草稿、正在输入的拼音和候选页，收起后再打开也保留外观。重新连接默认浅色。输入区下方平时放常用标点，打拼音时原地显示候选词。

维护时保持 `linkpad_session.panel_layout` 与 `rklink_overlay.h` 的 `remote_fit` 取整一致，每次从原始画幅算起。键盘布局不变时只提交顶部 176 行（96 行编辑区和 80 行快捷标点或候选区，有警告时另加 44 行），切换语言或提示条时更新完整布局。若显示硬件拒绝缩放，本次连接会重试旧的紧凑键盘。更换 `rklink`、Python 布局和预渲染缓存后重新连接即可，不需要重启系统。

先点电脑画面中的输入框，再打开「键盘」。默认「本地编辑」，选词、退格、删除、插入和换行都留在盒子里。左右键移动插入点，上下键跳到开头和末尾。写好后点「输入电脑」整段输入一次，不附加回车。与手机相同，最多 512 个 UTF-16 单元。若焦点或权限不对，请检查目标窗口，勿盲目重发。按钮只确认已提交发送，不代表目标应用已经接受。

点「本地编辑」切换到「直接输入」，选好的词和普通按键直接发给电脑。收起键盘和切换模式时保留已写好的草稿，退出远控或失去控制权限时清除。未选的拼音不会自动发送。工具栏快捷键仍直接操作电脑。

装有词库时默认中文。输入 `dazi` 后点「打字」或按空格选本页首项，箭头翻页。点地球键切换中文和英文，Shift 切换大写和符号。有拼音时退格删除一个字母，Esc 或 × 清空拼音，回车保留拼音字母。一次最多 32 个拼音字符，可以分词输入。西安可以键入 `xi'an`。

### 离线中文输入

桌面和远控共用 [Rime](https://github.com/rime/librime) 与 [朙月拼音](https://github.com/rime/rime-luna-pinyin) 的简体方案。使用发行版预编译词表，查询在后台进程完成。拼音通过匿名管道传递，用户目录位于私有内存临时目录，退出时清理。只呈现覆盖整段拼音的候选，避免选择前半个词时丢掉后文。以下为 Ubuntu 24.04 ARM64 上的构建步骤。

```sh
sudo apt-get install --no-install-recommends librime-dev rime-data-luna-pinyin
cc -O2 -Wall -Wextra -Werror rime_query.c -lrime -o rime_query
sudo install -m 755 rime_query /opt/slint_os/rime_query
```

一并部署 `rime_engine.py`、`pinyin_ime.py` 与 `linkpad_*.py`。确认 `mac` 用户可以执行助手并写入 `/dev/shm`。用实际远控 Python 环境跑 `python3 -B -m unittest -v test_linkpad_pinyin test_linkpad_ime`，检查本机 Rime 用例没有跳过。未安装 Rime 或引擎异常时保留原词库作为后备。在安装 Pinyin2Hanzi 的 Python 环境下运行 `python3 -B pinyin_ime.py --build-index`，给远控账户读取 `pinyin-index.sqlite3` 的权限。两个词库都不可用时仍支持英文。

### 构建与部署

沿用上面的 `out` 和 `tgz`。准备[固定版本的 MPP 头文件压缩包](https://codeload.github.com/rockchip-linux/mpp/tar.gz/9b56348cc61393c84662e6d6dd78feae67773a36)。参考环境另需 `libdrm-dev`、`libgstreamer1.0-0`、`python3-cryptography`、Noto CJK 字体，以及可用的 Noble ARM64 软件源索引。

```sh
mpp="$HOME/Downloads/mpp-9b56348cc61393c84662e6d6dd78feae67773a36.tar.gz"
bash build_rklink.sh "$out/rk-lib" "$tgz" "$mpp" "$out/linkpad"
```

[构建脚本](build_rklink.sh)在空输出目录解包 GStreamer、WebRTC、JSON-GLib、Pillow 等依赖，不修改系统库。离线构建可加第五个参数，指向按脚本 `packages` 清单备好的可信 deb 目录。保留构建产物 `rklink`、`linkpad-runtime/` 和前一步的 `rk-lib/`，部署到 `/opt/slint_os/`。三个路径及应用源码由 root 管理，禁止普通账户写入。

在板上准备好字体后，从源码目录[预生成](linkpad_layout.py)工具栏与键盘。更换字体或修改布局后重跑。生成的 15 个 `.bar` 和 10 个 `.hdr` 只缓存固定布局，随本机运行库部署，勿加入源码包。缺少缓存时使用 Pillow 现场绘制。

```sh
rt="$out/linkpad/linkpad-runtime"
LD_LIBRARY_PATH="$rt/lib:$out/rk-lib" PYTHONPATH="$rt/python" \
  /usr/bin/python3 -sB linkpad_layout.py "$rt/layouts"
```

同步部署同一版桌面和 Dock 资源。「电脑」的窗口编号是 9，在 Dock 上占第 8 个位置。窗口、启动台、分屏、调度中心和合成动画都引用这个编号。只更新可执行程序会漏掉入口或触控。保留原设备设置与个人素材，按[首次配置](SECURITY.md#linkpad-首次配置)建立独立身份。启动器通过 `unshare` 和 [rklink_session.sh](rklink_session.sh) 将显示交给 `mac` 账户，需要 `video`、`render` 组、挂载命名空间和解码节点。旧 X11 入口无需启用。

### 验证

在参考板独立构建目录中按以下方式验证回环协商。使用临时插件注册表，不连接电脑、不接管实际画面。此项不测硬解吞吐量。

```sh
(
  rt="$out/linkpad/linkpad-runtime"
  tmp=$(mktemp -d) || exit 1
  trap 'rm -f -- "$tmp/plugins.bin" "$tmp/timing"; rmdir -- "$tmp"' EXIT
  gcc -std=c11 -Wall -Wextra -Werror test_rklink_timing.c -o "$tmp/timing" || exit 1
  "$tmp/timing" || exit 1
  unset GST_PLUGIN_PATH GST_PLUGIN_PATH_1_0 GST_REGISTRY_1_0
  export LD_LIBRARY_PATH="$rt/lib:$out/rk-lib" GST_PLUGIN_SYSTEM_PATH_1_0="$rt/plugins"
  export GST_REGISTRY="$tmp/plugins.bin" RKLINK_BINARY="$out/linkpad/rklink"
  /usr/bin/python3 -B -m unittest -q test_rklink
)
```

时序测试检查 RTP 重排窗口和解码后追帧的边界。接收端初始窗口 42 毫秒，按活动流量、往返时间、抖动和丢包调到 12～84 毫秒。下游不按时间戳等时播放，窗口大小无法直接换算为画面延迟。

改动大键盘后，先运行 `python3 -B -m unittest test_linkpad_bar test_linkpad_session test_linkpad_ime`。在私有工作区中，将 `FFMPEG_INCLUDE` 指向包含 `libavutil` 的头文件目录，在源码根目录运行 `gcc -DRKLINK -I. -I"$FFMPEG_INCLUDE" -I/usr/include/libdrm board/tests/test_rklink_keyboard.c -ldrm -o "$tmp/keyboard" && "$tmp/keyboard"`，其中 `tmp` 为新建的临时目录。此测试用内存模拟显示缓冲区，检查按压反馈、局部刷新、失败回滚与收起后的画幅，不占用屏幕。实际硬件缩放仍要在重新连接时确认。

实机用测试画面检查四角点击、双指滚动、键盘展开前后的坐标、断线松键与退出后的壁纸和亮度。用连续变化画面对照电脑采集和发送、盒端解码与显示提交计数。静止画面允许降帧。最后确认原手机授权仍可重新连接。

## 如何贡献

1. 新增源码或测试时同步更新 [PUBLIC_FILES.txt](PUBLIC_FILES.txt)。公开提交仅包含清单中的文件，勿直接上传开发目录。独立 Git 仓库中可执行 `python -B source_check.py --git --test` 比对索引并重跑测试。[持续集成配置](.github/workflows/checks.yml)仅用于构建前检查。
2. 修改歌词时，在有 Cairo、Pango、Noto CJK、libdrm 开发头文件、GCC 和 libzstd 的 ARM64 Linux 上运行 `bash check_mv.sh`。它用临时目录测试 36 种构图和 6 段动画，不占用显示或音频。配景由 Node 24 离线预生成，可在装好构建依赖后用 `npm --prefix lyric-mv-tools run build` 重建。依赖安装命令为 `npm --prefix lyric-mv-tools ci --ignore-scripts`。
3. 修改 Dock 时用 Windows PowerShell 7 执行 `pwsh -NoProfile -File ./pack_dock.ps1 -Check` 核对图标顺序与像素数据。图标生成工具另需 resvg-py 和 Pillow。
4. 涉及性能时记录测试板、驱动、亮度、视频原帧率和操作序列。对比相同条件下的延迟、显示提交间隔、CPU、内存和温度。屏幕刷新率、视频帧率和 UI 重绘次数要分开报告。硬件视频层需检查最终合成画面。不要在日常设备上直接运行会注入触摸或接管显示的基准测试。

## 发布状态

本分支为开发版源码存档，保留仓库的 [LICENSE](LICENSE)。发布前请核对[第三方依赖与素材](THIRD_PARTY.md)，完成代码授权、服务权限和安装回退检查。
