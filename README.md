# SlintMac OS

**一台 2 GB 内存的 RK3528 盒子，能带动怎样的 2K 触控桌面？**

SlintMac OS 是为 Rockchip RK3528 打磨的 Linux 触控桌面。手指拖动窗口时，Slint 负责界面，硬件合成器负责窗口缩放、收束和 Dock 动效。视频播放时，支持的媒体可以经 MPP 解码，通过 DMA-BUF 送到显示图层。歌词动画根据播放进度逐字推进，使用预先生成的字形与配景。

[下载 v0.2.1](https://github.com/qiushuibaicheng/SlintMac-OS/releases/tag/v0.2.1) · [部署指南](docs/RELEASE.md) · [构建与测试](docs/BUILD.md) · [安全说明](SECURITY.md) · [GPL-3.0-only](LICENSE)

<p align="center"><img src="ui/assets/apps.png" width="54" alt="启动台"> <img src="ui/assets/music.png" width="54" alt="音乐"> <img src="ui/assets/video.png" width="54" alt="视频"> <img src="ui/assets/douyin.png" width="54" alt="短视频"> <img src="ui/assets/focus.png" width="54" alt="专注"> <img src="ui/assets/photos.png" width="54" alt="相册"> <img src="ui/assets/activity.png" width="54" alt="活动监视器"> <img src="ui/assets/settings.png" width="54" alt="设置"></p>

| 在哪里体验 | 能做什么 |
| --- | --- |
| 桌面 | 点 Dock 打开或收起窗口，拖动、并排、切换，进入调度中心 |
| 影音 | 浏览视频，管理音乐收藏和播放队列，切换沉浸式歌词版式 |
| 触控 | 本地拼音、快捷设置、蓝牙音频、手机键盘和临时收件箱 |
| 板级适配 | 静态或动态壁纸、硬件亮度处理、触摸唤醒，以及可选的 HDMI 开机检查 |

参考设备输出 **2048 × 1536 @ 60 Hz**。实际帧率取决于解码、图层和负载。项目基于现有 Armbian 系统，发布包不含系统镜像、引导程序或刷机工具。其他板卡请先阅读[硬件要求](docs/BUILD.md#参考设备与环境)。

## v0.2.1 鼠标与实体键盘

接上鼠标后，拖住标题栏移动窗口，拖住右下角调整大小。指向 B 站或抖音卡片、歌曲列表、队列或分页歌词，向下滚动翻到下一页，向上滚动返回。长段歌词仍可在页内滚动。触屏可继续使用原来的手势。

| 快捷键 | 用途 |
| --- | --- |
| `Alt+Tab` / `Alt+Shift+Tab` | 在当前桌面切换窗口 |
| `Ctrl+M` / `Ctrl+W` | 最小化 / 关闭当前窗口 |
| `Ctrl+↑` / `Ctrl+←` / `Ctrl+→` | 调度中心 / 上一个桌面 / 下一个桌面 |
| `Ctrl+空格` 或 `Alt+空格` | 打开桌面搜索，用方向键选择，回车打开 |
| `Ctrl+F` | 在 B 站或曲库搜索，在抖音打开分享链接输入框 |
| `Page Up` / `Page Down` | 在 B 站和抖音列表翻页 |
| 空格 / `Esc` | 音乐播放或暂停 / 退出当前输入或面板 |

编辑时输入框优先处理按键。B 站搜索框内用 `Ctrl+空格` 切换中英文。ARM64 包附带[可选 LinuxFB 优化](docs/RELEASE.md#可选的-linuxfb-输入优化)，目标是在参考屏上让鼠标移动和窗口拖动尽量稳定在 60 帧/秒。

## v0.2.0 图形加速

Dock 滑动时只重绘发生变化的图标区域，窗口收束和还原减少了重复的背景绘制。沉浸播放时，Mali-450 可提前绘制下一帧唱片，CPU 同时处理歌词和频谱。没有可用 GPU 或下一帧未及时完成时，桌面会继续使用 CPU 绘制。详见[硬件分工与验证](docs/BUILD.md#gpu-唱片与离屏验证)。

## 从哪里开始

- 想在盒子上体验，请先核对[参考设备和依赖](docs/BUILD.md#参考设备与环境)。[下载 ARM64 包](https://github.com/qiushuibaicheng/SlintMac-OS/releases/download/v0.2.1/SlintMac-OS-v0.2.1-rk3528-arm64.tar.gz)，按[部署指南](docs/RELEASE.md)生成运行目录。
- 想改界面，从 [ui/app.slint](ui/app.slint) 打开，图标与默认静态壁纸在 [ui/assets/](ui/assets/)。
- 想改交互，从 [主界面入口](src/desktop/main.py) 或 [启动器](src/system/launcher.py) 开始。在 [tests/](tests/) 能找到与功能同名的测试目录。

## 项目地图

| 目录 | 内容 | 常用入口 |
| --- | --- | --- |
| [src/desktop/](src/desktop/) | 桌面、窗口、调度中心、壁纸 | [窗口控制](src/desktop/window_controller.py) · [动效](src/desktop/window_motion.py) · [壁纸](src/desktop/hardware_wall.py) |
| [src/music/](src/music/) | 音乐库、播放队列、歌词、封面 | [播放器](src/music/music_player.py) · [歌词](src/music/music_masks.py) · [音源接口](src/music/sources/) |
| [src/video/](src/video/) | 视频浏览、预加载与切换 | [播放会话](src/video/feed_session.py) · [视频列表](src/video/douyin_app.py) |
| [src/input/](src/input/) · [src/sharing/](src/sharing/) | 输入法、手势、手机键盘、文件收发 | [拼音](src/input/rime_engine.py) · [收件箱](src/sharing/inbox.py) |
| [src/system/](src/system/) · [config/](config/) | 系统启动、蓝牙音频、会话配置 | [音频](src/system/bt_audio.py) · [会话](src/system/native_session.py) |
| [ui/](ui/) | Slint 窗口、组件和素材 | [Dock](ui/shell.slint) · [沉浸播放](ui/listening.slint) · [静态壁纸](ui/assets/horizon.png) |
| [native/](native/) | C 合成器、视频、音频与原生输入组件 | [独立合成器](native/rkcomp.c) · [动效](native/rkfx.h) · [硬解播放器](native/rkplay.c) |
| [scripts/](scripts/) · [tools/](tools/) | 板端构建、设备检查、生成图标与歌词配景 | [构建脚本](scripts/build_release.sh) · [素材工具](tools/artwork/) · [歌词配景](tools/lyric-mv/) |
| [tests/](tests/) · [benchmarks/](benchmarks/) | 回归测试和性能基准 | [桌面测试](tests/desktop/) · [原生测试](tests/native/) · [触控基准](benchmarks/bench_compositor.py) |
| [board/](board/) · [docs/](docs/) | 板级适配、部署和开发说明 | [屏幕恢复](board/cd1000/) · [设备部署](docs/RELEASE.md) · [硬件验证](docs/BUILD.md) |

## 在电脑上验证

使用 Python 3.12，在仓库根目录运行。第一条命令只用 Python 标准库，第二条需要先安装 [Python 依赖](requirements.txt)。

```sh
python -B source_check.py --test
python -B source_check.py --ui
```

测试在临时目录运行。部分测试会监听本机回环地址，硬件专用项目按环境跳过。界面检查编译深浅两种主题，不会打开窗口。完整中文渲染验证还需要 Linux、Cairo、Pango 和中文字体。

## 从源码生成运行目录

```sh
python -B source_check.py --stage build/runtime
```

仓库按功能存放源文件。上面的命令将[公开清单](PUBLIC_FILES.txt)中运行所需的文件放入**全新的** `build/runtime/`，保留盒子上使用的模块名、相对路径和脚本执行权限。运行目录已存在时命令会停止，避免覆盖文件。开发时修改对应的源码，再生成到新目录。

部署时请按[部署指南](docs/RELEASE.md)补齐原生程序和系统依赖。使用 `--stage build/bench --dev` 可额外带上测试、原生源码和性能基准。部分基准会占用显示或模拟触控，请先阅读[实机验证说明](docs/BUILD.md#合成器验证)。

## 参与开发

新增文件时同步更新 [PUBLIC_FILES.txt](PUBLIC_FILES.txt)。提交前在独立 Git 检出中运行 `python -B source_check.py --git --test`，确认索引与清单一致。更多步骤见[开发说明](docs/BUILD.md#如何贡献)和[持续集成](.github/workflows/checks.yml)。

## 许可

项目自有代码按 [GNU GPL 3.0](LICENSE)（`GPL-3.0-only`）发布。另见[第三方组件与资源](docs/THIRD_PARTY.md)。
