---
name: deploy
description: Deploy, inspect, upgrade, or roll back a Labtender dashboard host on Raspberry Pi OS or Linux with systemd. Use for 安装看板主机、部署树莓派、升级、回滚和主机排障. For client connection to an existing dashboard use setup.
---

# 部署 Labtender 主机

安装插件不会安装看板。这里管理单台 Linux 主机，不提供跨节点组网。仅连接已有看板时用同插件的 `setup`。打印、排队和设备控制不属于部署。

## 找到目标

使用用户指定的主机和普通服务账户，在目标机本地终端或已获准的 SSH 会话操作。目标不明确就询问主机名和账户。不要扫描、猜地址、改 SSH 信任或索要密码、打印机访问码。先只读检查，诊断请求不做安装或重启。

```sh
id -un
uname -sm
python3 -V
ip -br -4 addr
systemctl --user show labtender.service -p LoadState,ActiveState,FragmentPath,DropInPaths
loginctl show-user "$(id -u)" -p Linger
df -h "$HOME"
```

支持能运行用户级 systemd 的 Linux，推荐 64 位和 Python 3.13，最低 3.11。需有 venv、pip、iproute2、CA 证书。缺依赖时先说明需要的系统变更，在获准后按发行版安装。Debian 系可用 `sudo apt-get install python3-venv iproute2 ca-certificates`。相机转码按需安装 ffmpeg，照片打印按需安装 cups-ipp-utils，.local 解析按需安装 avahi-daemon。退出登录仍需常驻时检查并按需启用 `loginctl enable-linger "$USER"`。不修改防火墙或开放公网。

## 获取正式包

可在能访问 GitHub 的工作站执行。以本技能所在目录为起点，将 `latest` 换成用户指定的稳定标签即可锁定版本。

```sh
work=$(mktemp -d)
python3 scripts/fetch.py latest --output "$work"
```

脚本仅从 EkilyHQ/labtender 正式 Release 取包并比对 GitHub 资产 SHA-256。失败就停止，不回退 main 或运行未经验证的脚本。如果工作站和主机不同，用 scp 将输出的一个压缩包传至目标用户新建的私有临时目录。在主机上将 `sha256sum` 与脚本输出比对，一致后再解压。不要传送工作区、凭据或旧主机数据。以下命令在目标机临时目录执行，将变量 version 设为回执里的纯数字版本号（如 0.19.0），不带标签前缀 v。

```sh
tar -xzf "labtender-$version.tar.gz"
cd "labtender-$version"
python3 deploy/host.py check
```

## 选择一项操作

- 新装时核实网卡和私网 CIDR，多网卡不确定时询问。运行 `python3 deploy/host.py install --interface "$interface" --lan "$cidr"`。初始设备为空。本机打开 `http://127.0.0.1:8080`。手机等终端通过目标主机的 Tailscale IPv4 访问同一端口。本机原生 Tailscale 运行中、地址已绑定且能核实来源节点时自动开放完整看板。普通局域网、校园网和公网均不提供网页或只读入口。
- 升级或回滚前先在看板核对任务、传输和待确认预检。无法确认时与使用者协调维护时间。status 只验证服务，不代表没有人在操作。
- 升级前用 `python3 deploy/host.py status` 核实当前版本。说明服务会短暂离线、现有 MCP 会话及未完成确认会失效。正在发送任务、预检待确认或有人在操作时先等完成。若有运行中打印且未获准此时切换，先协调时机。运行 `python3 deploy/host.py upgrade`。仅在用户明确要迁移原版手工安装且已核实服务路径时追加 `--adopt`。自定义单元、额外配置或端口冲突时停下说明，勿强行替换。
- 明确要求回滚时核对 `~/.local/share/labtender/previous-version` 与目标是否一致，运行 `python3 deploy/host.py rollback`。只切换代码和环境，保留当前数据，不擅自恢复快照。即使当前版本已故障也可显式回滚。失败时先查当前服务与私有备份，不重复切换。

## 验收与连接

运行 `python3 deploy/host.py status`。核对实际版本、服务、页面和只读 MCP，区分空看板和已接入设备。若失败只读检查 `systemctl --user is-active labtender` 和必要的本机服务日志，报告已脱敏的原因和恢复状态。不要回传私有配置或原始日志。

从客户端核实目标地址可达，向用户给出实际 URL、版本、设备数和权限。Bambu 接入需用户自有的 Bambu Studio `cert/printer.cer`，通过主机回环管理端口的 SSH 隧道录入设备。详见安装包内 `deploy/README.md`。用户需要连接插件时交给 `setup` 的表单，保留现有权限选择，不代填或授权。
