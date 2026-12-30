# 第三方组件与资源

项目自有代码按 [GPL-3.0-only](../LICENSE) 发布。各第三方项目、商标和服务受其自身条款约束。本项目与所提及的平台没有隶属关系。

| 对象 | 当前分发边界 | 发布前检查 |
| --- | --- | --- |
| 项目代码与界面 | [文件清单](../PUBLIC_FILES.txt) 列出本次源码 | 修改及分发时请保留许可文本和版权声明 |
| Slint | 虚拟环境另装 [1.19.1b1](https://pypi.org/project/slint/1.19.1b1/)。v0.2.1 ARM64 包另附可选的 LinuxFB 输入运行库 | 本次修改版选用 GPL-3.0-only，见下方[对应源码](#输入运行库)和[上游许可选项](https://slint.dev/pricing) |
| Pinyin2Hanzi | 只声明 Python 依赖 | [PyPI 项目页](https://pypi.org/project/Pinyin2Hanzi/0.1.1/)标注 MIT。若分发安装包或词表，再核对词库来源并保留相应声明 |
| [librime](https://github.com/rime/librime)、[朙月拼音](https://github.com/rime/rime-luna-pinyin) | 提供独立查询程序及其源码。引擎和词典由目标系统另行安装 | 发布镜像或已链接的二进制前，按实际版本核对发行版的版权声明、源代码提供义务及各词库授权 |
| Jellyfin FFmpeg、MPP、ALSA、libdrm、zstd | 提供编译脚本，清单不含动态库、系统包或设备固件 | 记录具体构建选项、库版本与关联源码。附带二进制前逐项复核[FFmpeg 许可说明](https://ffmpeg.org/legal.html)和各库的声明 |
| Mesa、GBM、EGL、OpenGL ES | 提供独立的唱片渲染程序及源码，图形库和驱动由目标系统提供 | 核对设备的渲染节点、驱动和系统库版本 |
| 图标与歌词配景 | 保留生成脚本、必要图标、Dock 纹理、路径表与配景。Node 依赖只用于构建 | 复查所有输出的来源，包括品牌元素。构建机上的 Pillow、resvg-py、@resvg/resvg-js 和字体不随源码附带 |
| 第三方服务与脚本 | 保留应用接口代码和合成测试数据。无个人登录态、实际音源脚本或歌曲目录 | 核对接口使用条款、商标和素材使用范围。独立项目不代表相关平台 |
| 壁纸、人物和预览 | 不含动漫视频、照片、角色包、录屏、设备截图和本地演示 | 静态壁纸保留项目内的[远岬矢量图](../ui/assets/horizon.svg)及由[生成器](../tools/lyric-mv/build_horizon.cjs)直接渲染的[原生尺寸 PNG](../ui/assets/horizon.png)。第三方动态视频须遵守 [MoeWalls 使用条款](https://moewalls.com/terms-of-service/)约束，本发行包不分发这些视频 |

## 输入运行库

v0.2.1 ARM64 包中的 `build/pointer/slint/` 基于 Slint 1.19.1b1。修改后的 Slint 绑定及项目输入补丁按 [GPL-3.0-only](../LICENSE) 分发。下载同一版本的 [SlintMac-OS-v0.2.1-input-sources.tar.gz](https://github.com/qiushuibaicheng/SlintMac-OS/releases/download/v0.2.1/SlintMac-OS-v0.2.1-input-sources.tar.gz) 可取得上游源码包、实际构建改动、锁定的依赖及构建说明。依赖的版本和许可见附件内的 `PACKAGES.json`、`LICENSE` 和 `THIRD_PARTY_NOTICES.md`。再次分发运行库时请一并提供匹配的源码，保留版权和许可声明。

## 可选角色的署名

可选角色制作工具适配 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet) 的鲸鱼娘素材。角色原型「溟月」来自 [@上善无形](https://space.bilibili.com/4456176)，女仆鲸鱼娘设计来自 [@ZipZipPipe](https://space.bilibili.com/4168597)。按照[上游形象授权](https://github.com/PC2005-cloud/dsh-pet)和 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/deed.zh-hans)，相关形象的使用涉及署名、非商业和相同方式共享要求。清单保留可选的素材制作工具，未纳入角色原图、动画和衍生动作包。

## 提交前

在独立项目根目录核对 Git 索引与清单，审阅每个新文件的内容和 Git 历史。检查日志、地址、凭据、二维码、版权声明和二进制来源。清单检查负责范围和可运行性，不能发现所有敏感内容或证明许可完备。密钥曾进入公开历史时应撤销并轮换。
