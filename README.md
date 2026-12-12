# Labtender

Ekily 的轻量实验室看板。树莓派在本地收集打印机和主机状态，手机与桌面浏览器可查看实时总览。第一版支持 Bambu Lab A1 和 X2D，界面为简体中文。

通过 TLS 连接局域网 MQTT，按序列号验证证书，订阅设备报告并定期请求完整状态。仅发送 `pushall`，没有设备控制入口。不依赖云端账号，不保留历史记录或摄像头画面。打印结束仅表示设备报告完成，成品需要人工检查。

## 本地体验

使用 Python 3.13 和 Node.js 22.12+。模拟模式不连接任何设备。

```sh
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
npm ci
npm run build
LABTENDER_DEMO=1 python -m uvicorn app:app --no-proxy-headers
```

打开 http://127.0.0.1:8000 。修改前端后重新构建，或在后端加上 `--port 8080`，另开终端执行 `npm run dev`。测试使用同一虚拟环境。

```sh
python -m unittest discover -s tests
npx playwright install chromium
npm test
```

## Raspberry Pi 部署

在开发机构建前端，将 `dist/`、`app.py`、`printers.py`、`requirements.txt`、`deploy/` 复制到 Pi 的 `~/.local/share/labtender/`。在 Pi 上执行以下步骤。确保打印机支持局域网 MQTT，并为设备保留稳定地址。

```sh
cd ~/.local/share/labtender
umask 077
python3.13 -m venv venv
venv/bin/pip install -r requirements.txt
mkdir -p ~/.config/labtender ~/.config/systemd/user
cp -n deploy/example.json ~/.config/labtender/config.json
```

在 Pi 编辑私有配置。填写实际网卡、受信 IPv4 网段、允许的主机名和设备列表。每台打印机使用唯一的短 ID、局域网地址、序列号和访问码。从自己的 Bambu Studio 资源目录复制 `cert/printer.cer` 到 `~/.config/labtender/printer.cer`。不要将私有配置或证书提交至 Git。更新配置后重启服务。

```sh
chmod 700 ~/.config/labtender
chmod 600 ~/.config/labtender/{printer.cer,config.json}
install -m 644 deploy/labtender.service ~/.config/systemd/user/
loginctl enable-linger "$USER"
systemctl --user daemon-reload
systemctl --user enable --now labtender
curl http://127.0.0.1:8080/healthz
```

服务只运行一个采集进程。用 `systemctl --user status labtender` 查看服务，使用 `journalctl --user -u labtender` 排查启动问题。卸载服务用 `systemctl --user disable --now labtender`，私有配置另行保留或处理。

## 访问边界

局域网通过 Pi 的 IPv4 或配置中的主机名访问 8080 端口。网段内免登录，任何获准访问者都能看到任务名和设备状态。HTTP 本身没有加密，仅适合可信网络。请勿配置公网端口转发、Funnel、反向代理或转发请求的本机服务。

使用 Tailscale 时直接访问 Pi 的 Tailscale IPv4。每 10 秒从本机 Tailscale 获取同一账户下未打标签的节点地址，查询失败时拒绝该通道。不要通过子网转发或 NAT 代理访问，否则无法按原始设备身份判断。保持 `--no-proxy-headers`。未开启跨域访问。

## 只读 API

| GET | 响应 |
| --- | --- |
| /healthz | 采集循环健康状态与在线设备数 |
| /api/v1/overview | 全部设备、主机状态、采样时间、模拟标志 |
| /api/v1/devices | 设备列表 |
| /api/v1/devices/{id} | 单设备，未知 ID 返回 404 |
| /api/v1/system | CPU、温度、内存、磁盘和运行时间 |
| /api/v1/events | SSE，每次发送完整总览 JSON |
| /openapi.json | FastAPI 接口说明 |

时间戳为 Unix 秒，剩余时长为分钟，温度为摄氏度。未报告的数值使用 null。设备断开或超过 45 秒没有新遥测时清除实时读数，保留最近接收时间。没有报告材料的槽位显示未知。不能根据未报告的余量判断耗材已用尽。

MIT © Ekily

旧版打印机 CA 可能缺少 keyUsage 扩展。若 Python 3.13 因此拒绝连接，可在该设备配置中填写 `certificate_sha256`，值为经独立可信渠道验证的设备叶证书 DER 字节的 SHA-256 小写十六进制摘要。此模式使用常规证书链校验，并同时检查序列号与设备指纹。证书更换后需重新核实指纹。不要直接信任未经验证的网络证书。
