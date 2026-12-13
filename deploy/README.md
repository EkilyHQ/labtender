# Labtender 主机安装与恢复

Release 提供预构建看板、设备模板、Python 服务、MCP 和客户端 ZIP。主机无需 Node.js。适用于 64 位 Raspberry Pi OS 或其他支持用户级 systemd 的 Linux，建议 Python 3.13，最低 3.11，并且要有对应平台的依赖轮子。单台主机运行一个看板。多节点组网尚未提供。

## 下载

已安装 Codex 插件可直接说「在我的树莓派上部署 Labtender」，告诉智能体要使用的 SSH 主机别名和普通账户。只需连接已有服务时选「设置」。

手动安装可从 [正式版本](https://github.com/EkilyHQ/labtender/releases) 选定标签，下载对应的 `labtender-版本.tar.gz` 和 `SHA256SUMS`。在目标主机新建的私有目录里校验，核对 GitHub 资产的 SHA-256 后再解压。GitHub 自动生成的源码归档不含前端构建。示例使用 0.19.0，其他版本请替换版本号。

```sh
version=0.19.0
sha256sum "labtender-$version.tar.gz"
grep -F "  labtender-$version.tar.gz" SHA256SUMS
# 仅在两个摘要与 GitHub 发布资产一致后继续
tar -xzf "labtender-$version.tar.gz"
cd "labtender-$version"
python3 deploy/host.py check
```

## 初次安装

使用目标服务账户，不要以 root 运行部署程序。Debian 系统按需安装 `python3-venv iproute2 ca-certificates`。摄像头转码需要 `ffmpeg`，照片打印需要 `cups-ipp-utils`。如需开机自动运行且退出登录不断开，检查 `loginctl show-user "$USER" -p Linger` 并按需执行 `loginctl enable-linger "$USER"`。运行 `ip -br -4 addr`，将示例替换成你信任的实际接口和网段。

```sh
python3 deploy/host.py install --interface eth0 --lan 192.168.1.0/24
python3 deploy/host.py status
```

启用 Avahi 且主机已使用对应名称时，可以在 install 后追加 `--host lab.local`。它只将域名加入允许列表。访问 `http://主机IPv4:8080/` 或对应的 .local 地址。主机从 PyPI 安装依赖。离线可在相同系统和 Python 环境用 `python3 -m pip download --only-binary=:all: -r requirements.txt -d wheels`，将目录安全复制到主机，然后在 install 或 upgrade 时追加 `--wheelhouse /path/to/wheels`。

新装不附带任何设备，局域网管理默认关闭。可信网段访问者能看到任务与现场画面，HTTP 不加密，禁止公网转发。工作站可执行 `ssh -N -L 127.0.0.1:8081:127.0.0.1:8081 pi`（替换 SSH 别名），浏览器访问 http://127.0.0.1:8081 管理。Bambu 设备需要将自己的 Bambu Studio 资源 `cert/printer.cer` 以 0600 权限放入主机的 `~/.config/labtender/`，在管理页填写访问码。可在已安装版本目录执行 `venv/bin/python hms_catalog.py 039 20P` 下载对应系列的中文 HMS 码表，或用 `--source` 从本机官方资源导入。变更后在合适时机重启服务。未导入时仍显示原始告警码。

Codex 安装来源为 `EkilyHQ/labtender`，选择 Ekily Lab 中的 Labtender。用「设置」填写看板地址，不要填写打印机 IP。默认只读。需要排队或打印时，主机的私有配置和客户端表单都须授权。将 `~/.config/labtender/config.json` 的 `lan_management` 设为 true 并重启会向整个受信局域网开放免登录管理和打印，只在明确需要且网络可信时操作。每次开印仍需本人确认。

## 升级与回滚

用新发布包的目录运行以下命令。先确认没有上传、开印或等待确认的任务，安排短暂维护时间。重启会断开视频和 MCP，会话和待确认预检需要重新建立，不发送打印指令。

```sh
python3 deploy/host.py status
python3 deploy/host.py upgrade
python3 deploy/host.py status
```

旧版手工安装仅支持原版 `~/.config/systemd/user/labtender.service`，工作目录为 `~/.local/share/labtender`，使用默认端口及该目录的 venv。首次迁移用 `upgrade --adopt`，保留原目录以便回滚。自定义单元和覆盖配置需要单独检查。切换前要有足够空间容纳新版本、独立虚拟环境和全部私有数据的一份副本。

- 版本和环境在 `~/.local/share/labtender/releases/<版本>/`。服务单元指向实际版本。HMS 资源共用 `~/.local/share/labtender/hms/`。
- 私有配置、节点身份、队列、文件归档和照片保存在 `~/.config/labtender/`。升级和回滚先准备目标，再停服务，将数据及旧单元备份到 `~/.local/share/labtender/backups/`。请保护备份，定期检查磁盘占用。
- 激活后检查本地版本、页面和只读 MCP。若验证失败会尝试恢复旧服务。用 `systemctl --user status labtender` 和 `journalctl --user -u labtender -n 40` 在主机排查，勿公开包含私有信息的日志。
- 查看 `~/.local/share/labtender/previous-version`，确认目标后执行 `python3 deploy/host.py rollback`。回滚只切换代码与环境，不覆盖最新数据，不自动恢复旧队列。需要数据恢复时先停服务，保存当前数据，再由所有者核对具体备份和任务状态。首次新装没有旧版本可回滚。若首次激活失败且旧单元已撤销，修复原因后可使用同一版本和完全相同的参数继续，不会覆盖已修改的配置。
- 停用可执行 `systemctl --user disable --now labtender`。不会清理配置或打印历史。
