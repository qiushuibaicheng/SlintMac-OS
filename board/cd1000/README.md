# CD1000 的 HDMI 开机检查

本目录适用于 RK3528 CD1000 和 9.7 英寸 SingWon 触控屏，独立于桌面安装。服务只在开机阶段运行一次。启用后，若确认是登记的屏幕晚就绪，可能在桌面出现前额外重启一次。正常开机无需等候。服务不改引导参数、不覆盖 EDID、不写显示模式。

## 检查显示状态

检查顺序如下。面板支持什么、实际输出什么和桌面用什么尺寸需要分别确认。

```sh
journalctl -k -b -o short-monotonic | grep -Ei 'EDID block|failed to get edid|Update mode to|ddc read failed'
head /sys/class/drm/card0-HDMI-A-1/modes
grep -E 'Display mode|win0: ACTIVE' /sys/kernel/debug/dri/0/summary
cat /sys/class/graphics/fb0/{virtual_size,stride,bits_per_pixel}
journalctl -b -u slint-os -o cat | grep -E '^Rendering at|^KMS source'
systemctl is-enabled slint-display-guard.service
journalctl -b -u slint-display-guard.service --no-pager
```

## 限制与退出

- 只有当前启动的首个 VOP 模式为 720p60，且此前既读到全零又读取失败时，才检查是否需要重试。还要求原屏 EDID 全文指纹、校验和与时序匹配，触控存在，当前输出与帧缓冲一致且无 2K 可选项。只在开机 60 秒内、系统仍在启动、桌面未起且无登录会话时允许动作。原屏在这个窗口内一直没就绪时会放弃。
- `/run/slint-display-guard.checked` 防止同一次启动重复检查。`/var/lib/slint-display-guard/retry` 在请求重启前写入并同步至磁盘。再次异常或重启命令失败时保留它，直至原屏以正常 2K 模式启动才清除。不要在故障循环中删除此标记。先检查接线、让屏幕先通电，确认显示稳定后手动正常重启。
- 仅查看当前状态用 `/usr/bin/python3 -ISB /usr/local/lib/slint-display-guard/display_guard.py`。不加参数不会触发重启。服务不常驻，正常结果是 enabled，检查结束后 inactive。停用用 `systemctl disable slint-display-guard.service`。无需改动 slint-os 或网络。

## 复测与迁移

在此目录运行 `python -B -m unittest -v test_display_guard`，所有测试只用临时目录和模拟重启。实机验证过一次人工温重启恢复、当前 2K 只读检查、服务依赖顺序，以及用实机 EDID 和模拟重启回放两次异常再恢复。未刻意中断屏幕供电来触发自动重启。

迁移前先验证同型设备正常识别原屏并已通过测试，确认愿意允许上述单次重启。设备指纹仅在该机生成，换屏应先停用本服务。以 root 从本目录安装。

```sh
set -eu
test "$(cat /sys/class/graphics/fb0/virtual_size)" = "2048,1536"
grep -q 'Display mode: 2048x1536p60' /sys/kernel/debug/dri/0/summary
test "$(wc -c < /sys/class/drm/card0-HDMI-A-1/edid)" = 256
install -d -m 0755 /usr/local/lib/slint-display-guard
install -m 0644 display_guard.py /usr/local/lib/slint-display-guard/
install -m 0644 slint-display-guard.service /etc/systemd/system/
umask 077
sha256sum /sys/class/drm/card0-HDMI-A-1/edid | cut -d' ' -f1 > /etc/slint-display-guard.sha256
systemd-analyze verify /etc/systemd/system/slint-display-guard.service
/usr/bin/python3 -ISB /usr/local/lib/slint-display-guard/display_guard.py
systemctl daemon-reload
systemctl enable slint-display-guard.service
```
