# Deprecated SMB/CIFS Mounts

本目录下的 `mnt-nas-pve-volumes.{mount,automount}` 与 `mnt-pc-github.{mount,automount}` 已弃用，仅保留单元定义存档，不再部署到 Docker 主机。

## 弃用原因

2026-12-28 检查确认，Docker 主机（`docker.lan.kokomi.site`）上所有容器（含运行中与已停止）、Docker volume 及宿主机定时任务均已不再依赖 `/mnt/nas/pve/volumes` 和 `/mnt/pc/github`，全部使用本地存储（`/var/lib/docker/volumes/` 与 `/opt/data/`）。

对应的 systemd 单元与 Samba 凭据文件已从 Docker 主机移除。
