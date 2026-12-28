# SlintMac OS v0.1.0

首次公开的 RK3528 开发者版本。窗口和 Dock 共用硬件动效，音乐界面支持随封面变化的色彩、36 种歌词构图和 6 段动画。支持静态壁纸、个人视频、离线中文输入和触摸唤醒。

## 选择下载

| 文件 | 用途 |
| --- | --- |
| `SlintMac-OS-v0.1.0-source.zip` | 完整公开源码、构建脚本、测试与静态资源。可在普通电脑检查 |
| `SlintMac-OS-v0.1.0-rk3528-arm64.tar.gz` | 同一份源码，另附在 ARM64 上编译的独立合成器、封面取色库和 Rime 查询程序 |
| `SHA256SUMS` | 上述两个包的 SHA-256 |

本版本面向已有 Armbian Noble、Rockchip 6.1 内核和匹配显示驱动的开发设备。请不要将压缩包写入 eMMC 或 SD 卡。硬件视频引擎的第三方运行库需在目标环境单独准备。服务账号、平台登录态、音源、个人壁纸和角色素材均不随包提供。

## 检查下载和设备

在下载目录运行以下命令。只下载一个包时，确认该文件名对应的行显示 OK。Windows 用户也可以用 `Get-FileHash 文件名 -Algorithm SHA256` 与校验文件逐字核对。

```sh
sha256sum --check --ignore-missing SHA256SUMS
tar -xzf SlintMac-OS-v0.1.0-rk3528-arm64.tar.gz
cd SlintMac-OS-v0.1.0
python3.12 -B source_check.py --test
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -B source_check.py --ui
.venv/bin/python -I -B check_device.py
```

最后一步会报告硬件、账户和可选组件。安装前缺少 `/opt/slint_os` 下的组件属于预期。先核对 RK3528、ARM64、32 位帧缓冲、分辨率、触控设备以及 `mac` 账户。设备驱动、LinuxFB 和 DRM 接口因板卡而异，通用模拟器无法完成这些检查。

## 在专用测试机试运行

1. 使用有独立 SSH 恢复通道的开发设备，按 [README](README.md#参考设备与环境) 核对依赖。ARM64 包依赖系统提供的 libdrm、libgomp、GdkPixbuf、zstd 及其运行库。可选的中文输入需要 librime 和简体朙月拼音。用 `ldd ./rkcomp`、`ldd ./rime_query` 检查已核验的本地二进制。
2. 在普通账户下完成检查，审阅[权限和网络说明](SECURITY.md)。新装时将发布清单内文件和所需的 ARM64 产物安装到空的 `/opt/slint_os`。源码、库和程序由 root 管理，禁止其他账户写入。不要覆盖已有安装或将开发目录的账户数据带入新机。
3. 在安装目录用 Python 3.12 重新创建受信任的 `.venv` 并按上面的步骤安装依赖。虚拟环境里的脚本使用绝对路径，不能直接搬运。核对 `mac` 用户及 audio、video、render 组，按需准备 `/home/mac/Downloads/Inbox`。
4. 先用静态桌面验证设备。在没有其他进程占用显示的情况下，由管理员在 `/opt/slint_os` 运行 `.venv/bin/python launcher.py`。前台试运行会接管显示，结束时在启动终端按 Ctrl+C。若需定位动效问题，可临时设置 `SLINT_NO_FX=1`。本包不自动改动开机服务、网络、分区或固件。
5. 需要硬解视频时按[可选硬件视频引擎](README.md#可选的硬件视频引擎)构建 `rkstage`、`rkplay` 和 `rk-lib/`，安装后再进行板端验证。请自行取得媒体和第三方服务所需的授权。第三方服务可能随时变更。

## 复现发布包

使用干净的 Git 检出，运行 `python3 -B source_check.py --git --test`。在参考板上用普通用户执行以下命令。构建目录必须为尚未创建的新路径，运行过程不接管屏幕。

```sh
bash build_release.sh ./build/native
python3 -B package_release.py --native ./build/native --out ./dist
```

打包器只读取清单内的文件和三个指定产物。仅需源码 ZIP 时省略 `--native`。构建器不会复制已安装的桌面、用户目录或第三方库。源码采用 [GPL-3.0-only](LICENSE)，第三方组件信息见 [THIRD_PARTY.md](THIRD_PARTY.md)。
