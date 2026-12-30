# 构建、设备适配与性能验证

以下命令从仓库根目录执行，适用于 v0.2.1 和当前主分支。旧版请参阅 [v0.2.0 构建说明](https://github.com/qiushuibaicheng/SlintMac-OS/blob/v0.2.0/docs/BUILD.md)或 [v0.1.0 部署说明](https://github.com/qiushuibaicheng/SlintMac-OS/blob/v0.1.0/RELEASE.md)。

- [参考设备与环境](#参考设备与环境)
- [构建与验证键鼠支持](#构建与验证键鼠支持)
- [在 ARM64 Linux 构建合成器](#在-arm64-linux-构建合成器)
- [合成器验证](#合成器验证)
- [可选的硬件视频引擎](#可选的硬件视频引擎)
- [熄屏与触摸唤醒](#熄屏与触摸唤醒)
- [离线中文输入](#离线中文输入)
- [如何贡献](#如何贡献)

## 本地开发与定位问题

- 修改 Python 代码请编辑 `src/` 下的功能模块。盒子使用同一个模块搜索路径，运行树会保留原有文件名。不要在不同分类中添加同名模块，检查器会报告冲突的两个路径。
- 修改界面时可以直接用 Slint 编辑器打开 `ui/app.slint`。图片路径以 `ui/` 为基准，无需先生成运行目录。
- 运行 `python -B source_check.py --test` 可重建临时运行树并执行测试。需要单独调试某个测试时可按下面的例子生成开发目录。每次修改源码后用新目录重新生成，以免测到旧代码。

```sh
python -B source_check.py --stage build/debug --dev
(cd build/debug && python -B -m unittest test_window_controller)
```

- 如果出现 `Review missing manifest entries`，确认文件归类和 [PUBLIC_FILES.txt](../PUBLIC_FILES.txt) 一致。如果新建功能目录或增加新的文件类型，也要相应更新 [source_check.py](../source_check.py) 中允许的路径和目录映射。
- 不要把 `build/`、`dist/`、本地账号、播放记录、调试截图或私人媒体加入公开清单。

## 参考设备与环境

开发参考机使用 RK3528、ARM64、2 GB 内存、Armbian Noble、6.1 系列 Rockchip 内核和 2048 × 1536 的 60 Hz 触控屏。硬件路径依赖板卡的显示、解码和触控驱动。其他型号需要重新验证显示图层、输入设备、分辨率和权限。

建议在目标机单独创建 Python 环境。以下操作只安装 Python 依赖，不注册服务。

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -B source_check.py --ui
.venv/bin/python -I -B tools/check_device.py
```

[设备检查](../tools/check_device.py)仅读取平台信息和文件元数据。退出码 0 表示参考硬件、账户和 Python 包符合，1 表示这些条件存在差异，2 表示当前平台不是 Linux。可选功能单独列出。检查全程在本机进行。

- 显示依赖 `/dev/fb0`、`/dev/dri/card0`。参考配置在 2048 × 1536、32 bpp 下优先使用 LinuxFB，默认缩放为 1.8。
- 媒体使用 FFmpeg、ffprobe、mpv、ALSA。Rockchip 硬解依赖 `/dev/mpp_service` 和 DMA heap。蓝牙使用 BlueZ、BlueALSA 及其 ALSA 插件、Python D-Bus、rfkill、bluetoothctl。音量控制可用 amixer 或 pactl。
- 网络和扫码使用 ip、nmcli、ping、qrencode。可选脚本功能依赖隔离的 QuickJS 运行时、unshare 和 setpriv。未提供第三方音源配置。
- 参考安装目录为 `/opt/slint_os`，启动入口是此目录的 `.venv/bin/python launcher.py`。启动器会接管显示、处理交接文件和管理子进程。低权限任务使用本机账户 `mac`、audio/video/render 组以及 `/home/mac/Downloads/Inbox`。本项目尚无通用安装器，请先核对[安全说明](../SECURITY.md)。

## 构建与验证键鼠支持

快捷键和滚轮随界面源码提供。使用 ARM64 发行包时，直接按[部署指南](RELEASE.md#可选的-linuxfb-输入优化)复制预编译的输入运行库。

从源码构建可选的 Slint LinuxFB 补丁时，准备 ARM64 Linux、Python 3.12、Rust 1.95 或更高版本、Cargo、C 工具链、pkg-config，以及 libinput、libudev、libdrm 和 xkbcommon 开发包。下载 [Slint 1.19.1b1 的 PyPI 源码包](https://pypi.org/project/slint/1.19.1b1/#files)，放在项目根目录。[构建脚本](../tools/build_pointer.py)会核验 SHA-256、解包到新目录并应用补丁。首次构建需准备 Cargo 依赖。以下命令假设已生成 `build/runtime/`。

```sh
PYO3_PYTHON="$PWD/.venv/bin/python" .venv/bin/python -B tools/build_pointer.py slint-1.19.1b1.tar.gz build/input
cp -R build/input/pointer build/runtime/
```

要复建发布版本，请先按[配套源码包](THIRD_PARTY.md#输入运行库)内的 README 使用锁定依赖和补丁构建。可给上面的脚本追加 `--binary 路径/libslint_python.so`，把已编译的目标库与同版本 Python 文件整理到一起。保留虚拟环境中的原版 Slint，以便设置 `SLINT_STOCK_INPUT=1` 对照。

在装有 Slint 和桌面显示后端的开发电脑上，以下测试使用隐藏组件，直接检查快捷键、输入焦点和滚轮翻页。无需连接盒子。

```sh
SLINT_TEST_KEYS=1 python -B tests/desktop/test_hardware_keys.py
SLINT_TEST_WHEEL=1 python -B tests/input/test_wheel.py
```

LinuxFB 路径先逐个计算相对位移和边界，再按约 16.67 毫秒的间隔发送最新位置。按键、滚轮、触控和松手前立即交付剩余位移。首帧完整复制，后续只复制渲染器返回的变化区域。触控事件本身不合并。硬件动画不可用时，用上下边界和尺寸标签预览窗口位置，避免重绘整个窗口。以下单元测试和内存基准不会打开显示设备，请从源码根目录执行。

```sh
mkdir -p build
rustc --edition=2024 --test benchmarks/bench_pointer.rs -o build/test_pointer
./build/test_pointer
rustc --edition=2024 -O benchmarks/bench_pointer.rs -o build/bench_pointer
./build/bench_pointer
```

基准比较完整的 2048 × 1536 帧与两个 48 × 48 矩形的复制成本。实际重绘面积由 UI 决定。测完整桌面请加载发布包里的原生尺寸 PNG，逐帧渲染 SVG 会显著改变测量结果。计时应从连续移动开始，到最后一次移动为止，另查停顿后松手的落点。

实屏验收时，在同一台测试机上分别用原版和优化版移动鼠标、拖动窗口、滑过 Dock，检查按住再松开、换向和贴边时的响应与残影。再用手指重复拖动和翻页。60 Hz 是参考屏刷新率，离屏耗时无法证明实际显示帧率。

## 在 ARM64 Linux 构建合成器

只用静态壁纸也能使用硬件动画。先准备 GCC、OpenMP、libdrm 开发头文件、libzstd、GdkPixbuf 和 SVG 加载器。单独构建不需要 FFmpeg、MPP、视频文件或网络。下面的命令生成新程序，随后在内存中验证纯黑像素、窗口移开后的背景、收束和软件视频传递。测试不会打开显示设备。

```sh
bash scripts/build_rkcomp.sh ./rkcomp
gcc -O2 -Inative -fopenmp -pthread -I/usr/include/libdrm -ffunction-sections -fdata-sections \
    tests/native/test_rkcomp.c -Wl,--gc-sections -ldrm -lm -o ./test_rkcomp
OMP_WAIT_POLICY=PASSIVE ./test_rkcomp
```

使用 [部署步骤](RELEASE.md) 生成运行目录。部署时将 `rkcomp` 放在应用根目录，保留 `assets/horizon.png`、`assets/horizon.svg`、`assets/dock.rgba` 和 `lyric-scenes.zst`，可执行程序与素材应由 root 持有且禁止组和其他用户写入。没有硬件显示条件时保留 Slint 桌面和软件亮度。可用 `SLINT_NO_FX=1` 临时关闭硬件动画进行定位。

Slint 和硬件合成器按相同顺序选择壁纸。优先使用设备自己的 `coast.png`，其次加载已按屏幕原生分辨率 2048 × 1536 栅格化的 `horizon.png`，最后回退到 `horizon.svg`。只保留 SVG 会增加软件重绘成本。源码中的静态资源放在 `ui/assets/`。修改矢量图后在开发机执行以下命令，生成器只写入公开的 PNG。单独运行最后一条可检查两者一致性。

```sh
npm --prefix tools/lyric-mv ci --ignore-scripts
node tools/lyric-mv/build_horizon.cjs
node tools/lyric-mv/build_horizon.cjs --check
```

### GPU 唱片与离屏验证

`rkcomp` 和 `rkstage` 共用[异步调度](../native/rkdisc_async.h)。独立的 [GLES 进程](../native/rkgpu_disc.c)只在沉浸播放时工作，使用两块 416 × 544 的 DMA-BUF 和只读封面，最多保留一个未完成请求。首次绘制、亮度改变或结果迟到时由 CPU 绘制。若启动失败或进程中断，当前播放继续使用 CPU。

在 Noble 上构建辅助程序需要 GBM、EGL 和 GLES2 头文件，可使用 `libgbm-dev`、`libegl-dev`、`libgles-dev`。仅编译这个组件时执行 `bash scripts/build_gpu_disc.sh ./rkgpu_disc`。默认发行构建已经包含它。

参考板使用 Lima/Mali-450、`/dev/dri/renderD129` 和 `/dev/dma_heap/system`。安装时由 root 持有 `/opt/slint_os/rkgpu_disc`，权限 0755。合成器通过 `setpriv` 将渲染进程降权到 nobody 和 render 组。移植前请核对本机的渲染节点和组权限。诊断时可在设备上建立 `/run/slint-os/no-gpu-disc`，下次进入沉浸播放时禁用 GPU，删除该标记即可恢复。

对比 Dock 和窗口的离屏绘制时，给脚本传入旧源码的 `native/` 路径。脚本分别验证静态、视频背景下的像素一致性，再列出耗时。编译 GPU 基准时使用普通账户和独立工作目录，仅在对 DMA heap 和渲染节点有适当访问权限的开发环境运行。

```sh
bash scripts/check_fx_offscreen.sh ../previous/native 3
mkdir -p build/gpu
bash scripts/build_gpu_disc.sh build/gpu/rkgpu_disc
gcc -O3 -mcpu=cortex-a53 -fopenmp -Inative -DDISC_COMPACT benchmarks/bench_gpu_dma.c -lm -o build/gpu/bench_gpu_dma
(cd build/gpu && OMP_DYNAMIC=FALSE OMP_WAIT_POLICY=PASSIVE ./bench_gpu_dma system)
```

基准对比合成封面的像素、透明度和多档亮度，统计 GPU 绘制及缓冲读取开销。验收时区分离屏耗时和实际显示提交间隔。面板 60 Hz 的单帧预算约 16.67 ms，离屏耗时不含垂直同步和其他桌面负载。

### 合成器验证

先确认最终画面再测帧率。[硬件亮度回归测试](../tests/native/test_rkcomp_kms.c)需要参考板的显示写回支持。测试短暂显示灰色图案，只在内存检查合成像素。先安排异常退出自动恢复桌面并停止正式显示服务，确保没有并发的显示控制者。下列命令会独占显示。

```sh
gcc -O2 -Inative -fopenmp -pthread -I/usr/include/libdrm -ffunction-sections -fdata-sections \
    -DRKGRAB_CHECK tests/native/test_rkcomp_kms.c native/rkgrab.c -Wl,--gc-sections -ldrm -lm -o ./test_rkcomp_kms
timeout -k 1 9 ./test_rkcomp_kms --exclusive
```

基准灰度 120，亮度 58%、20%、100%、58% 应分别得到 81、45、120、81（每通道容差 3）。临时 ARGB 覆盖与归还后也应得到 81。结束时检查主平面仍活动、Writeback 的 `crtc=(null)`，再恢复正式服务。若底图正常但回读为零，检查仅有两层时遮光层是否使用 AR24。XR24 在参考板上会使整屏变黑，即使亮度参数、帧率和原图完全正常。

先运行 `python3 -B source_check.py --stage build/bench --dev`，在生成的 `build/bench/` 中准备所需的硬件程序和测试素材。下列基准脚本从这个目录运行。

[窗口与 Dock 触控基准](../benchmarks/bench_compositor.py)会注入真实触控，需独占显示、暂停正式服务、设置退出恢复并在隔离的测试目录使用。两种壁纸的操作序列相同。用 [后台静音播放器](../benchmarks/bench_music_soak.py) 的 `--background` 模式测试并发。用 [沉浸播放基准](../benchmarks/bench_listening.py) 的 `--kms --decoder --wall coast` 或 `--wall anime` 测试带封面和同步歌词的静音样本。应用界面的重画次数与合成器提交次数要分别报告。

验证启动与收放动画时，给 `bench_compositor.py coast` 和 `bench_compositor.py anime` 分别追加 `--check-launch`。增加 `--cold` 会跳过首轮 Dock 预热，直接模拟 86 毫秒点按，单独验证首次打开。基准在空桌面点击启动台，检查 `op=10` 从图标过渡到真实窗口的首次提交编号 `content_step`。值为 0 表示没有接到应用画面，不能只凭缩放卡片的提交频率验收。用 `op=1` 和 `op=2` 分别核对收起、还原。快速连点会中断过渡，减少动态效果时允许直接显示。

硬件计数器记录相邻显示提交经过的刷新周期。窗口日志中 `full_ms` 计入开场和主体之间的交接，`full_late` 统计额外经过的刷新周期，`full_gap` 是最大间隔。首次响应、帧间隔和应用内容加载时间是三个不同指标。手指停住、暂停音乐、画面静止时合成器允许休眠。

## 可选的硬件视频引擎

使用 Bash、GCC、OpenMP、libdrm 开发头文件、libzstd、libasound、dpkg-deb 和 tar。在独立的非特权构建目录运行。脚本核对输入的 SHA-256，解包私有库，不会安装系统包。参考输入为 [Jellyfin FFmpeg 8.1.3-2 Noble ARM64 包](https://github.com/jellyfin/jellyfin-ffmpeg/releases/download/v8.1.3-2/jellyfin-ffmpeg8_8.1.3-2-noble_arm64.deb)和[同一标签的源码压缩包](https://codeload.github.com/jellyfin/jellyfin-ffmpeg/tar.gz/refs/tags/v8.1.3-2)。

在源码目录执行以下命令，将 `deb` 和 `tgz` 改为已核验的本地文件路径，输出目录需尚不存在。

```sh
deb="$HOME/Downloads/jellyfin-ffmpeg8_8.1.3-2-noble_arm64.deb"
tgz="$HOME/Downloads/jellyfin-ffmpeg-8.1.3-2.tar.gz"
out="$PWD/build/video"
bash scripts/build_rkstage.sh "$deb" "$tgz" "$out"
bash scripts/build_rkplay.sh "$tgz" "$out/rk-lib" "$out/rkplay"
```

产物为 `rkstage`、`rkplay`、`music_tint.so` 和 `rk-lib/`。检查 `resolved.txt` 与播放器实际链接的库，特别是 `libswresample.so.6`。部署还需让受信任的 `rkplay_session.sh` 可执行。编译完成后请先用隔离测试机检查显示和声音，再考虑安装为服务。

## 熄屏与触摸唤醒

顶部电源键、系统菜单和控制中心的「熄屏」使用同一入口。桌面交还显示后，启动器一次性将 32 位帧缓冲和行尾填充清零，保持 HDMI 有效信号，阻塞等待触控屏的新按下事件。不循环刷黑帧。此时壁纸解码和桌面合成进程已退出。若帧缓冲无法使用，会回退到关闭 HDMI 再侦测的路径。

参考屏的驱动板在断开 HDMI 时可能显示蓝色。软件黑画面能避免无信号蓝屏，无法确认独立供电的背光已关闭。验收时核对实际合成输出、唤醒后分辨率与图层，不能只看进程状态。接口约定见 [test_sessions.py](../tests/system/test_sessions.py)。

## 离线中文输入

桌面支持 [Rime](https://github.com/rime/librime) 的简体朙月拼音。查询在本地工作进程完成，进程退出时清理内存目录。发行包已编译 `rime_query`。Ubuntu Noble 可安装 `librime1t64` 和 `rime-data-luna-pinyin`，从源码编译还需 `librime-dev`。若未安装，仍可使用 Pinyin2Hanzi。

```sh
cc -O2 -Wall -Wextra -Werror native/rime_query.c -lrime -o rime_query
python3 -B source_check.py --stage build/ime
.venv/bin/python -B build/ime/pinyin_ime.py --build-index
```

可选的 [CD1000 屏幕恢复工具](../board/cd1000/README.md) 独立于桌面，不会随桌面自动启用。它只适用于经核对的屏幕，启用前请阅读其中的开机重试条件。

## 如何贡献

1. 新增源码或测试时同步更新 [PUBLIC_FILES.txt](../PUBLIC_FILES.txt)。公开提交仅包含清单中的文件，勿直接上传开发目录。独立 Git 仓库中可执行 `python -B source_check.py --git --test` 比对索引并重跑测试。[持续集成配置](../.github/workflows/checks.yml)会从源码 ZIP 重新生成运行目录，检查关键资源和脚本的执行权限。
2. 修改歌词时，在有 Cairo、Pango、Noto CJK、libdrm 开发头文件、GCC 和 libzstd 的 ARM64 Linux 上运行 `bash scripts/check_mv.sh`。它用临时目录测试 36 种构图和 6 段动画，不占用显示或音频。配景由 Node 24 离线预生成，可在装好构建依赖后用 `npm --prefix tools/lyric-mv run build` 重建。依赖安装命令为 `npm --prefix tools/lyric-mv ci --ignore-scripts`。
3. 修改 Dock 时用 Windows PowerShell 7 执行 `pwsh -NoProfile -File ./tools/artwork/pack_dock.ps1 -Check` 核对图标顺序与像素数据。图标生成工具另需 resvg-py 和 Pillow。
4. 涉及性能时记录测试板、驱动、亮度、视频原帧率和操作序列。对比相同条件下的延迟、显示提交间隔、CPU、内存和温度。屏幕刷新率、视频帧率和 UI 重绘次数要分开报告。硬件视频层需检查最终合成画面。不要在日常设备上直接运行会注入触摸或接管显示的基准测试。
