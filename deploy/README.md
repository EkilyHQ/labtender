# Labtender 主机安装与恢复

Release 提供预构建看板、设备模板、Python 服务、MCP 和客户端 ZIP。主机无需 Node.js。适用于 64 位 Raspberry Pi OS 或其他支持用户级 systemd 的 Linux，建议 Python 3.13，最低 3.11，并且要有对应平台的依赖轮子。单台主机运行一个看板。安装后可在「设置 → 工作室 → 本机 → 共享实验室」与同一 Tailscale 网络内的 Windows 或 Linux 主机相互配对。详见[Windows 安装与组网](https://github.com/EkilyHQ/labtender/blob/main/deploy/windows/README.md)。

## 看板更新

旧版 Pi 首次按下文的 `upgrade` 流程升级到带更新器的发行版，先确认没有正在发送的打印任务。正式版使用默认回环端口 8081、看板端口 8080 和标准用户级 systemd 安装目录。源码运行、自定义端口与演示服务不自动安装。

在「设置 → 工作室 → 本机 → 程序更新」查看状态。默认每天检查一次官方稳定 Release。可直接点击「更新本机」，也可选择自动安装。切换前可取消。主机只接受官方仓库指定平台的 HTTPS 资产，重新核对标签、文件名、字节数和 GitHub 的 SHA-256。在「安装包下载源」选择 GitHub 官方直连（默认）、GH Fast 或 GH-Proxy。仅将公开安装包的下载地址交给所选加速源，不发送访问凭据。加速下载失败或校验不符时重新直连，官方版本和校验值不可用或直连校验失败则保留当前版本。更新程序需要联网上 GitHub，Linux 还要能安装锁定的 Python 依赖。

- 自动更新仅等待正在发送的打印任务。切换前再次核对，发送中则保留更新安排。已持久化的普通排队任务不阻塞更新，不会因更新自动开印。
- Pi 由同一用户的独立 systemd 任务准备新目录，停止旧服务后先做私有备份，切换单元并核对服务状态、版本及只读 MCP。失败时恢复原服务，不用旧备份覆盖用户数据。切换期间看板会短暂断线，MCP 需重新连接。
- 个人数据、历史、队列、照片、节点身份和配对保存在原位置。只在本机保存 `software-update.json` 和私有更新密钥。失败的同一版本不反复自动安装。检查空间、网络和 `journalctl --user -u labtender-update -u labtender.service` 后重试。

## 数据同步和灾难恢复

0.31.0 起，从本机「设置 → 工作室 → 本机 → 共享实验室」创建或加入工作室。成员间自动互连，旧配对保留。可信局域网使用 UDP 18742 发现和 TCP 18742 加密传输。校园网建议选择「仅用 Tailscale 开启」。原生 Tailscale 主机间使用 TCP 8080，Surge 路径使用隧道内 TCP 18742。看板访问范围需另行配置。接收切片任务的主机另行安装 Bambu Studio。详见[工作室成员与直连](HOST-PLUGINS.md#工作室成员)。

**0.27.0 升级提醒**　[工作室 Mesh](HOST-PLUGINS.md#工作室-mesh) 会让现有配对网络的管理用户通过中间主机查看现场画面、操作设备和管理队列。升级前请核对所有相连的管理入口，解除不再信任的配对。3D 开印仍要求本人确认清床。

从 0.23.0 起，已有直接配对的兼容主机自动互存持久副本。「设置 → 工作室」点击对应主机可查看传输进度、空间和可恢复版本。升级前核对配对范围。默认不备份设备连接配置。0.24.0 升级后旧照片仍在本机，旧采集开关暂停。开启「保存清床照片」后，新照片、标注和关联记录会在直接配对的兼容主机上共享并备份。关闭保留已有照片。请先阅读[离线恢复与密钥保管](RECOVERY.md)，按需启用加密并在其他主机验证恢复。用于更新回滚的本机备份与工作室副本分开保存。

## 下载

已安装 Codex 插件可直接说「在我的树莓派上部署 Labtender」，告诉智能体要使用的 SSH 主机别名和普通账户。只需连接已有服务时选「设置」。

手动安装可从 [正式版本](https://github.com/EkilyHQ/labtender/releases) 选定标签，下载对应的 `labtender-版本.tar.gz` 和 `SHA256SUMS`。在目标主机新建的私有目录里校验，核对 GitHub 资产的 SHA-256 后再解压。GitHub 自动生成的源码归档不含前端构建。示例使用 0.22.1，其他版本请替换版本号。

```sh
version=0.22.1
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

本机打开 `http://127.0.0.1:8080`。手机等终端通过目标主机的 Tailscale IPv4 访问同一端口。本机原生 Tailscale 运行中、地址已绑定且能核实来源节点时自动开放完整看板。普通局域网、校园网和公网均不提供网页或只读入口。

新装不附带设备。没有 Tailscale 时可从工作室成员管理，或在可信工作站执行 `ssh -N -L 127.0.0.1:8081:127.0.0.1:8081 pi` 后打开 `http://127.0.0.1:8081`。请勿公开转发回环端口。

MCP 仅接受本机回环连接，包括查询、会话、上传和路由。请在运行客户端的电脑上启动看板，使用 `http://127.0.0.1:8080`。原来的远程地址需重新配置。本机看板通过工作室访问远端设备，连接失败时不切换到远端 MCP。 排队和开印还需本机启用 `lan_management`。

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
- Linux / Pi 手动和网页升级成功并通过健康检查后，自动保留当前版本、上一个版本和本次切换前的私有备份。仅清理受管理的旧版本和备份，保留工作室副本和手工安装目录。安装失败、同版重试和回滚不清理。清理异常会记录警告，已启动的新版本继续运行。
- 激活后检查本地版本、页面、更新服务和只读 MCP，等 MCP 会话关闭后才报告成功。刚启动的服务若通过版本与进程检查，但独立只读验证超时，更新器会保持服务运行，等 60 秒后从头复查一次。验证不通过、权限异常或再次超时都会触发恢复旧服务，不会重新安装或重放任务。用 `systemctl --user status labtender` 和 `journalctl --user -u labtender -n 40` 在主机排查，勿公开包含私有信息的日志。
- 查看 `~/.local/share/labtender/previous-version`，确认目标后执行 `python3 deploy/host.py rollback`。回滚只切换代码与环境，不覆盖最新数据，不自动恢复旧队列。需要数据恢复时先停服务，保存当前数据，再由所有者核对具体备份和任务状态。首次新装没有旧版本可回滚。若首次激活失败且旧单元已撤销，修复原因后可使用同一版本和完全相同的参数继续，不会覆盖已修改的配置。
- 停用可执行 `systemctl --user disable --now labtender`。不会清理配置或打印历史。
