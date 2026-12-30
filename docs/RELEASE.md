# 部署与打包

## 先确认版本

| 手里的文件 | 使用哪份说明 |
| --- | --- |
| [v0.1.0 正式发行包](https://github.com/qiushuibaicheng/SlintMac-OS/releases/tag/v0.1.0) | 使用[该版本的部署步骤](https://github.com/qiushuibaicheng/SlintMac-OS/blob/v0.1.0/RELEASE.md)。该版本的源码和运行文件放在同一层，没有 `--stage` |
| [v0.2.0 发行包](https://github.com/qiushuibaicheng/SlintMac-OS/releases/tag/v0.2.0) | [该版本的部署步骤](https://github.com/qiushuibaicheng/SlintMac-OS/blob/v0.2.0/docs/RELEASE.md)，未包含 `build/pointer/` |
| [v0.2.1 发行包](https://github.com/qiushuibaicheng/SlintMac-OS/releases/tag/v0.2.1)、主分支或开发包 | 继续阅读本文，先生成运行目录，再部署 |

目标为已有 Armbian Noble、Rockchip 6.1 内核和匹配显示驱动的 ARM64 开发设备。请勿将压缩包写入 eMMC 或 SD 卡。服务账号、平台登录态、第三方音源、个人壁纸和角色素材均需自行准备。

## 从当前源代码准备运行目录

以下命令从解压后的项目根目录或 Git 检出目录执行。使用普通用户和独立的 Python 3.12 环境。请提前阅读[硬件要求](BUILD.md#参考设备与环境)和[安全说明](../SECURITY.md)。

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -B source_check.py --test --ui --stage build/runtime
.venv/bin/python -I -B build/runtime/check_device.py
```

设备检查仅报告状态。安装前缺少 `/opt/slint_os` 下的组件属于预期。先核对 RK3528、ARM64、32 位帧缓冲、分辨率、触控设备以及 `mac` 账户。非 Linux 电脑可以进行源码和 UI 检查，无法提供板端显示验证。

## 在参考板上准备原生组件

**ARM64 包**已在 `build/native/` 中提供四个组件，可以跳过编译，直接核对依赖。

**源码 ZIP 或 Git 检出**需要在板上准备 GCC、OpenMP、libdrm、librime、GBM、EGL 和 GLES 开发包，以及 GdkPixbuf、zstd 等运行库，再执行下面的编译命令。脚本拒绝覆盖已有输出目录。

```sh
bash scripts/build_release.sh ./build/native
```

确认产物来源及校验值后，将它们加入同一次构建的运行目录。

```sh
ldd build/native/rkcomp
ldd build/native/rkgpu_disc
ldd build/native/music_tint.so
ldd build/native/rime_query
install -m 0755 build/native/rkcomp build/native/rkgpu_disc build/native/rime_query build/runtime/
install -m 0644 build/native/music_tint.so build/runtime/
```

如果未安装 Mesa 或板卡不支持 GPU 预绘，可以省略 `rkgpu_disc`，唱片将用 CPU 绘制。详见[GPU 依赖与回退](BUILD.md#gpu-唱片与离屏验证)。

需要硬解视频时，按[视频引擎说明](BUILD.md#可选的硬件视频引擎)单独构建 `rkstage`、`rkplay`、`rk-lib/`，把它们放在运行目录顶层。中文输入的词典与其他系统依赖见[构建说明](BUILD.md)。

## 可选的 LinuxFB 输入优化

使用 **v0.2.1 ARM64 包**时，在生成运行目录后、部署前执行以下命令。使用源码版可按[构建步骤](BUILD.md#构建与验证键鼠支持)另行准备。跳过此项仍可使用快捷键和滚轮翻页。

```sh
ldd build/pointer/slint/slint.abi3.so
cp -R build/pointer build/runtime/
test -f build/runtime/pointer/slint/slint.abi3.so
```

保留虚拟环境中的原版 Slint。仅 LinuxFB 软件后端的桌面进程使用 `pointer/`，异常退出后启动器会用原版重试。需要对照或回退时，在启动器环境设置 `SLINT_STOCK_INPUT=1`，下次启动生效。不要将 `pointer/` 加入全局 `PYTHONPATH`。

## 在专用测试机试运行

1. 保留独立的 SSH 恢复通道。核对 `mac` 用户、audio、video、render 组，按需准备 `/home/mac/Downloads/Inbox`。
2. 新装时只将 `build/runtime/` **里面的文件**安装到空的 `/opt/slint_os/`。确保 `/opt/slint_os/launcher.py` 和 `/opt/slint_os/assets/dock.rgba` 存在。源码、库和程序由 root 管理，禁止其他账户写入。不要覆盖已有安装或带入开发目录中的账户数据。
3. 在安装目录用 Python 3.12 新建受信任的 `.venv` 并按前述步骤安装依赖。虚拟环境里的脚本使用绝对路径，不能直接搬运。
4. 先用静态壁纸验证设备。确保无其他进程占用显示，由管理员在 `/opt/slint_os` 执行 `.venv/bin/python launcher.py`。前台试运行会接管显示，结束时在启动终端按 Ctrl+C。定位动效问题可临时设置 `SLINT_NO_FX=1`。打包和生成目录均不会注册系统服务或更改分区、网络与固件。

## 生成开发包

仅需源码 ZIP 时运行第一条。如已编译四个 ARM64 组件，可改用第二条，同时生成 ZIP 和板端包。若还要附带 LinuxFB 优化，使用第三条。使用新的输出目录，避免与旧构建混放。

```sh
python3 -B package_release.py --out ./dist/source
python3 -B package_release.py --native ./build/native --out ./dist/arm64
python3 -B package_release.py --native build/native --pointer build/input/pointer --out dist/arm64-input
```

默认文件名使用 `SlintMac-OS-dev`。正式打包可用 `--version v主版本.次版本.修订号` 指定数字版本。打包器依据[公开清单](../PUBLIC_FILES.txt)保留源码目录结构，板端包另含四个原生组件以及显式指定的输入运行库。分发优化版时还需单独准备[对应源码和许可](THIRD_PARTY.md#输入运行库)，并把源码附件纳入校验清单。

在下载目录运行 `sha256sum --check --ignore-missing SHA256SUMS`，确认下载的每个文件都显示 OK。Windows 也可用 `Get-FileHash 文件名 -Algorithm SHA256` 与校验文件逐字核对。源码采用 [GPL-3.0-only](../LICENSE)，第三方组件信息见 [THIRD_PARTY.md](THIRD_PARTY.md)。
