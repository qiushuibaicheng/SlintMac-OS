# 发布前的来源与许可核对

本页记录依赖与素材来源。本存档保留仓库的 [LICENSE](LICENSE)，本页不授予额外权利。每次发布请按实际提交和产物复核。

| 对象 | 当前分发边界 | 发布前检查 |
| --- | --- | --- |
| 项目代码与界面 | [文件清单](PUBLIC_FILES.txt) 列出候选文件 | 核实贡献者、代码来源、项目名称和图标，保留许可证完整文本 |
| Slint | Python 环境另行安装，[参考版本](https://pypi.org/project/slint/1.19.1b1/) | [官方许可选项](https://slint.dev/pricing)列出适用嵌入式的 GPLv3 与商业选项。确认项目和分发方式适用的条款 |
| Pinyin2Hanzi | 只声明 Python 依赖 | [PyPI 项目页](https://pypi.org/project/Pinyin2Hanzi/0.1.1/)标注 MIT。若分发安装包或词表，再核对词库来源并保留相应声明 |
| [librime](https://github.com/rime/librime)、[朙月拼音](https://github.com/rime/rime-luna-pinyin) | 仅提供本项目的独立查询程序源码与接入代码。引擎、词典和编译文件由目标设备安装 | 发布镜像或已链接的二进制前，按实际版本核对发行版的版权声明、源代码提供义务及各词库授权 |
| Jellyfin FFmpeg、MPP、ALSA、libdrm、zstd | 提供编译脚本，清单不含动态库、系统包或设备固件 | 记录具体构建选项、库版本与关联源码。附带二进制前逐项复核[FFmpeg 许可说明](https://ffmpeg.org/legal.html)和各库的声明 |
| WebKitGTK、GTK、GStreamer、libyuv、libdav1d、Xorg、Openbox、Fcitx 5 | 浏览器、会话和解码插件以项目源码提供。可选 AV1 插件使用系统 libdav1d。依赖通过发行版安装，浏览器资料不随包分发 | 核对各发行版软件包及输入法词库的声明。发布镜像前另查实际打包的编解码插件、相关库和起始页第三方标识 |
| LinkPad、GStreamer、libnice、JSON-GLib、Pillow、cryptography | 保留盒端源码与[构建清单](build_rklink.sh)。不含 Windows 主机程序、私有运行库、配对信息或隧道配置 | 构建时按目标发行版取得依赖。若另行分发插件和库，按实际包版本复核许可与随附材料 |
| 图标与歌词配景 | 保留生成脚本、必要图标、Dock 纹理、路径表与配景。电脑图标由 [build_icons.py](build_icons.py) 的 remote 图形生成，Node 依赖只用于构建 | 复查所有输出的来源，包括品牌元素。构建机上的 Pillow、resvg-py、@resvg/resvg-js 和字体不随源码附带 |
| 第三方服务与脚本 | 保留应用接口代码和合成测试数据。无个人登录态、实际音源脚本或歌曲目录 | 核对接口使用条款、商标和素材使用范围。独立项目不代表相关平台 |
| 壁纸、人物和预览 | 不含动漫视频、照片、角色包、录屏、设备截图和本地演示 | 静态壁纸保留项目内的[远岬矢量图](assets/horizon.svg)及由[生成器](lyric-mv-tools/build_horizon.cjs)直接渲染的[原生尺寸 PNG](assets/horizon.png)。本机动态视频另受 [MoeWalls 使用条款](https://moewalls.com/terms-of-service/)约束，未获再分发授权 |

## 可选角色的署名

本机曾使用 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet) 的鲸鱼娘素材。角色原型「溟月」来自 [@上善无形](https://space.bilibili.com/4456176)，女仆鲸鱼娘设计来自 [@ZipZipPipe](https://space.bilibili.com/4168597)。本机版本经过裁切、缩放和动作重排。按照[上游形象授权](https://github.com/PC2005-cloud/dsh-pet)和 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/deed.zh-hans)，相关形象的使用涉及署名、非商业和相同方式共享要求。清单保留可选的素材制作工具，未纳入角色原图、动画和衍生动作包。

## 提交前

在独立项目根目录核对 Git 索引与清单，审阅每个新文件的内容和 Git 历史。检查日志、地址、凭据、二维码、版权声明和二进制来源。清单检查负责范围和可运行性，不能发现所有敏感内容或证明许可完备。密钥曾进入公开历史时应撤销并轮换。
