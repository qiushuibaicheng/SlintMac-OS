# SlintMac OS

**一台 2 GB 内存的 RK3528 盒子，能带动怎样的 2K 触控桌面？**

SlintMac OS 是为 Rockchip RK3528 打磨的 Linux 触控桌面。手指拖动窗口时，Slint 负责界面，硬件合成器负责窗口缩放、收束和 Dock 动效。视频播放时，支持的媒体可以经 MPP 解码，通过 DMA-BUF 送到显示图层。歌词动画根据播放进度逐字推进，使用预先生成的字形与配景。

[下载 v0.1.0](https://github.com/qiushuibaicheng/SlintMac-OS/releases/tag/v0.1.0) · [设备部署指南](RELEASE.md) · [安全说明](SECURITY.md) · [GPL-3.0-only](LICENSE)

<p align="center"><img src="assets/apps.png" width="54" alt="启动台"> <img src="assets/music.png" width="54" alt="音乐"> <img src="assets/video.png" width="54" alt="视频"> <img src="assets/douyin.png" width="54" alt="短视频"> <img src="assets/focus.png" width="54" alt="专注"> <img src="assets/photos.png" width="54" alt="相册"> <img src="assets/activity.png" width="54" alt="活动监视器"> <img src="assets/settings.png" width="54" alt="设置"></p>

| 在哪里体验 | 能做什么 |
| --- | --- |
| 桌面 | 点 Dock 打开或收起窗口，拖动、并排、切换，进入调度中心 |
| 影音 | 浏览视频，管理音乐收藏和播放队列，切换沉浸式歌词版式 |
| 触控 | 本地拼音、快捷设置、蓝牙音频、手机键盘和临时收件箱 |
| 板级适配 | 静态或动态壁纸、硬件亮度处理、触摸唤醒，以及可选的 HDMI 开机检查 |

参考设备输出 **2048 × 1536 @ 60 Hz**。实际帧率取决于解码、图层和负载。项目基于现有 Armbian 系统，发布包不含系统镜像、引导程序或刷机工具。其他板卡请先阅读[硬件要求](#参考设备与环境)。

## 先在普通电脑上验证

建议使用 Python 3.12。第一条命令无需安装 Python 第三方包，会将[发布清单](PUBLIC_FILES.txt)中的文件复制到临时空目录，运行单元测试，退出时清理。部分测试在本机回环地址开临时端口。硬件专用测试会按条件跳过。

```sh
python -B source_check.py --test
```

如已有匹配的 Slint Python 环境，可以加 `--ui` 编译窗口定义。这个步骤不会启动桌面服务、接管显示或打开窗口。

```sh
python -B source_check.py --ui
```

两种检查可以合并为 `python -B source_check.py --test --ui`。在 Linux 上完整验证中文歌词渲染还需要 Cairo、Pango 和 Noto CJK 字体。测试不需要真实账号、音乐、动漫壁纸或角色包。

## 如何阅读源码

| 目标 | 入口 | 运行时约束 |
| --- | --- | --- |
| 桌面和触控 | [launcher.py](launcher.py)、[main.py](main.py)、[app.slint](app.slint)、[desktop.py](desktop.py) | 主线程处理交互。网络、解码和大块像素处理在后台进行 |
| 窗口与 Dock | [window_controller.py](window_controller.py)、[window_motion.py](window_motion.py)、[rkfx.h](rkfx.h) | Python 传动作参数，硬件路径在设备侧合成 |
| 视频播放 | [rkplay.c](rkplay.c)、[rkdisplay.c](rkdisplay.c)、[rksound.c](rksound.c) | 检查 MPP、DMA-BUF、显示图层和音频路由 |
| 壁纸 | [hardware_wall.py](hardware_wall.py)、[video_wall.py](video_wall.py)、[rkstage.c](rkstage.c) | 仅受信任的预置视频可走专用图层。个人视频使用低权限路径 |
| 音乐与歌词 | [music_panel.py](music_panel.py)、[music_player.py](music_player.py)、[music_masks.py](music_masks.py)、[rkmovie.h](rkmovie.h) | 字形提前栅格化，动画按播放时间绘制。支持无角色的离屏测试 |
| 手机输入与收件 | [phone_kb_server.py](phone_kb_server.py)、[inbox.py](inbox.py)、[net_profile.py](net_profile.py) | 使用前阅读[网络与数据边界](SECURITY.md) |


全新安装默认使用「海岸」静态模式，显示随包提供的[远岬](assets/horizon.png)。即使安装了额外的视频包，也只在主动选择后启用。已有设置继续生效。缺少预置视频时隐藏对应卡片，仍可从收件箱选本地视频。静态和自选视频使用独立的 `rkcomp`。预置硬解视频使用 `rkstage`。两者共用同一套硬件合成、窗口过渡、Dock 和音乐绘制代码，同时只有一个进程控制显示。

## 参考设备与环境

开发参考机使用 RK3528、ARM64、2 GB 内存、Armbian Noble、6.1 系列 Rockchip 内核和 2048 × 1536 的 60 Hz 触控屏。硬件路径依赖板卡的显示、解码和触控驱动。其他型号需要重新验证显示图层、输入设备、分辨率和权限。

建议在目标机单独创建 Python 环境。以下操作只安装 Python 依赖，不注册服务。

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -B source_check.py --ui
.venv/bin/python -I -B check_device.py
```

[设备检查](check_device.py)仅读取平台信息和文件元数据。退出码 0 表示参考硬件、账户和 Python 包符合，1 表示这些条件存在差异，2 表示当前平台不是 Linux。可选功能单独列出。检查全程在本机进行。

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

## 熄屏与触摸唤醒

顶部电源键、系统菜单和控制中心的「熄屏」使用同一入口。桌面交还显示后，启动器一次性将 32 位帧缓冲和行尾填充清零，保持 HDMI 有效信号，阻塞等待触控屏的新按下事件。不循环刷黑帧。此时壁纸解码和桌面合成进程已退出。若帧缓冲无法使用，会回退到关闭 HDMI 再侦测的路径。

参考屏的驱动板在断开 HDMI 时可能显示蓝色。软件黑画面能避免无信号蓝屏，无法确认独立供电的背光已关闭。验收时核对实际合成输出、唤醒后分辨率与图层，不能只看进程状态。接口约定见 [test_sessions.py](test_sessions.py)。

## 离线中文输入

桌面支持 [Rime](https://github.com/rime/librime) 的简体朙月拼音。查询在本地工作进程完成，进程退出时清理内存目录。发行包已编译 `rime_query`。Ubuntu Noble 可安装 `librime1t64` 和 `rime-data-luna-pinyin`，从源码编译还需 `librime-dev`。若未安装，仍可使用 Pinyin2Hanzi。

```sh
cc -O2 -Wall -Wextra -Werror rime_query.c -lrime -o rime_query
.venv/bin/python -B pinyin_ime.py --build-index
```

可选的 [CD1000 屏幕恢复工具](board/cd1000/README.md) 独立于桌面，不会随桌面自动启用。它只适用于经核对的屏幕，启用前请阅读其中的开机重试条件。

## 如何贡献

1. 新增源码或测试时同步更新 [PUBLIC_FILES.txt](PUBLIC_FILES.txt)。公开提交仅包含清单中的文件，勿直接上传开发目录。独立 Git 仓库中可执行 `python -B source_check.py --git --test` 比对索引并重跑测试。[持续集成配置](.github/workflows/checks.yml)仅用于构建前检查。
2. 修改歌词时，在有 Cairo、Pango、Noto CJK、libdrm 开发头文件、GCC 和 libzstd 的 ARM64 Linux 上运行 `bash check_mv.sh`。它用临时目录测试 36 种构图和 6 段动画，不占用显示或音频。配景由 Node 24 离线预生成，可在装好构建依赖后用 `npm --prefix lyric-mv-tools run build` 重建。依赖安装命令为 `npm --prefix lyric-mv-tools ci --ignore-scripts`。
3. 修改 Dock 时用 Windows PowerShell 7 执行 `pwsh -NoProfile -File ./pack_dock.ps1 -Check` 核对图标顺序与像素数据。图标生成工具另需 resvg-py 和 Pillow。
4. 涉及性能时记录测试板、驱动、亮度、视频原帧率和操作序列。对比相同条件下的延迟、显示提交间隔、CPU、内存和温度。屏幕刷新率、视频帧率和 UI 重绘次数要分开报告。硬件视频层需检查最终合成画面。不要在日常设备上直接运行会注入触摸或接管显示的基准测试。

## 许可

项目自有代码按 [GNU GPL 3.0](LICENSE)（`GPL-3.0-only`）发布。另见[第三方组件与资源](THIRD_PARTY.md)。
