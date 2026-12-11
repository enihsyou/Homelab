# 客厅小米电视的 PVE HDMI 看板

PVE 在 `tty3` 用 labwc 驱动 `HDMI-A-1`。生产容器是 CT 108（`dashboard`），容器里的 Chromium 通过共享的 Wayland socket 显示看板。当前入口是 `https://ashboard.home.kokomi.site/`，可在容器的 `/etc/default/hdmi-kiosk` 更新 `KIOSK_URL`。

## 显示设置

- `prepare-output` 等待 Wayland socket 就绪，再通过 `wlr-randr` 将 HDMI 设为 `3840×2160 @ 30 Hz`，Wayland 缩放设为 `2`（200%）。
- 电视实测高约 70 cm，顶部约 30 cm 可见，折合约 926 个物理像素。缩放后全屏高 1080 个逻辑像素，labwc 的 `bottom="619"` 留出顶部 461 个逻辑像素，即 922 个物理像素。`chrome-*` 窗口匹配规则将应用最大化并去掉窗口装饰。[labwc 配置手册](https://labwc.github.io/labwc-config.5.html)
- Chromium 使用原生 Wayland 和 `--app`，跟随 Wayland 的 200% 缩放。专用 profile 的默认页面缩放为 100%，托管策略 `FullscreenAllowed` 为 `false`，避免网页全屏覆盖保留区域。

## 文件位置

`host/` 和 `dashboard/` 下的相对路径分别对应 PVE 宿主机和 CT 108 的根目录。宿主机需要 `labwc`、`wlr-randr` 和 `pve-hdmi-kiosk` 服务账号。CT 108 是 Debian 13 非特权容器，启用 `nesting`，安装 `chromium`、`chromium-sandbox`、`ca-certificates`、`fonts-noto-cjk` 和 `alsa-utils`，并使用独立的 `hdmi-kiosk` 服务账号。

- 宿主机 `pve-hdmi-kiosk.service` 先运行 [prepare-output](host/etc/pve-hdmi-kiosk/prepare-output)，再运行 [pve-hdmi-kiosk-connect](host/usr/local/sbin/pve-hdmi-kiosk-connect)。后者将 CT 108 的 `hdmi-kiosk` 组映射到宿主机，设置 socket 权限，再启动容器内的浏览器服务。两个脚本在宿主机上的权限均为 `0755`。
- CT 108 将宿主机专用的 `/var/lib/pve-dashboard-display` 以只读方式挂载到 `/mnt/pve-hdmi-kiosk`。首次部署前，在宿主机用 `install -d -m 0711 -o pve-hdmi-kiosk -g pve-hdmi-kiosk /var/lib/pve-dashboard-display` 创建挂载目录。容器连接 `/mnt/pve-hdmi-kiosk/wayland-0`。
- 音频通过 PVE 的 `dev0`、`dev1` 传入 `/dev/snd/controlC0` 和 `/dev/snd/pcmC0D3p`，容器内属组为 `audio`（GID 29），权限为 `0660`。容器通过 `/etc/asound.conf` 把默认播放设备定向到 `hdmi:CARD=PCH,DEV=0`。

## 启动和检查

CT 108 配置为 `onboot=0`，用 `pct start 108` 手动启动。宿主机看板服务通过 `systemctl enable pve-hdmi-kiosk.service` 随 CT 108 启动。部署到既有 PVE 时，先备份原 Weston 单元与 drop-in，再安装仓库中的 labwc 单元。修改系统单元后，在对应系统执行 `systemctl daemon-reload`。

## 跟随电视息屏和亮屏

宿主机的 [监听服务](host/etc/systemd/system/pve-hdmi-kiosk-screen.service) 通过 ADB 长连接，用 `app_process` 在电视端运行 [ScreenListener.java](tv/ScreenListener.java)。Java 监听器注册 Android 显示状态回调，通过标准输出报告 `ON` 或 `OFF`。断线后由 systemd 重连，重新读取电视当前的显示状态。

宿主机的 [事件处理脚本](host/usr/local/sbin/pve-hdmi-kiosk-screen) 每次先检查 `pve-container@108.service` 是否运行。CT 108 停止时，脚本忽略屏幕事件，保留当前终端。CT 108 运行时，息屏立即停止 labwc 和 Chromium，亮屏切到 `tty3` 并启动看板。

宿主机需要 `adb`、`python3`，以及电视对宿主机 ADB 公钥的授权。电视地址在 [pve-hdmi-kiosk-screen](host/etc/default/pve-hdmi-kiosk-screen) 中配置。用 JDK 和 Android SDK 的 `javac`、`d8` 构建 [ScreenListener.java](tv/ScreenListener.java)，将生成的压缩包放在宿主机 `/usr/local/share/pve-hdmi-kiosk/screen-listener.zip`。

```sh
javac --release 8 -cp /path/to/android.jar -d /tmp pve/hdmi-kiosk/tv/ScreenListener.java
d8 --min-api 28 --lib /path/to/android.jar --output /tmp/screen-listener.zip /tmp/ScreenListener.class
```

安装 `host/` 中的监听单元、地址配置和脚本后，将 `/usr/local/sbin/pve-hdmi-kiosk-screen` 权限设置为 `0755`，执行 `systemctl daemon-reload` 和 `systemctl enable --now pve-hdmi-kiosk-screen.service`。通过 `journalctl -u pve-hdmi-kiosk-screen.service` 检查看板启停事件。

已亮屏时可用一条 ADB 命令息屏，电视不会弹出电源菜单。

```sh
adb -s 192.168.9.125:5555 shell input keyevent KEYCODE_SLEEP
```

`KEYCODE_SLEEP`（223）只息屏。短时间息屏后，可先用 `adb shell dumpsys power` 确认 `Display Power: state=OFF`，再发送 `KEYCODE_POWER`（26）唤醒。电源键会翻转当前状态。这台电视实测未响应专用唤醒键 `KEYCODE_WAKEUP`（224）。[Android KeyEvent](https://developer.android.com/reference/android/view/KeyEvent)

## 手动检查

```sh
ssh pve 'systemctl start pve-hdmi-kiosk.service'
ssh pve 'systemctl is-active pve-hdmi-kiosk.service && pct exec 108 -- systemctl is-active hdmi-kiosk.service && cat /sys/class/tty/tty0/active'
ssh pve 'runuser -u pve-hdmi-kiosk -- env WAYLAND_DISPLAY=/var/lib/pve-dashboard-display/wayland-0 wlr-randr'
ssh pve 'pct exec 108 -- runuser -u hdmi-kiosk -G audio -- aplay -D default -t raw -f S16_LE -c 2 -r 48000 -d 1 /dev/zero'
```

`wlr-randr` 应显示当前模式 `3840×2160 @ 30 Hz`、`Scale: 2.000000`。用 `grim` 截图时，预期为 `3840×2160`，看板占满整个宽度和顶部 922 行。最后一条命令向 HDMI 写入一秒静音 PCM，用于检查音频设备权限和播放路由。
