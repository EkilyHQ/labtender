# Labtender

Ekily 的轻量实验室看板。树莓派在本地收集设备和主机状态，手机与桌面浏览器可查看实时总览。支持 Bambu Lab A1、X2D、Princiao Smart 2 Pro 和 Makera CNC 状态广播，也可用模板接入提供只读 HTTP JSON 接口的设备。界面为简体中文。

Bambu 设备通过 TLS 连接局域网 MQTT，按序列号验证证书，订阅设备报告并定期请求完整状态。常规采集只请求 `pushall`。具备本机管理权限的用户可以在现场画面下方切换机内灯。启用局域网免登录管理后，受信网段内的用户均可操作。`POST /manage/light` 仅接受本机设备 ID 和布尔值 `on`，固定向已验证的打印机发送机内灯 `ledctrl`。界面等待设备实际回报，十秒内没有确认会提示核对。固件可能拒绝控制，系统不会自动重试或更改打印任务。不依赖云端账号，打印记录仅保存在本机，不保存摄像头画面。打印结束仅表示设备报告完成，成品需要人工检查。

## 本地体验

使用 Python 3.13 和 Node.js 22.12+。模拟模式不连接任何设备。

```sh
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
npm ci
npm run build
LABTENDER_DEMO=1 python serve.py
```

打开 http://127.0.0.1:8080 。管理演示在 http://127.0.0.1:8081 ，配置仅存于内存。看板保留四台固定演示设备，也可以用四类协议添加模拟设备。修改前端后重新构建。测试使用同一虚拟环境。

```sh
python -m unittest discover -s tests
npx playwright install chromium
npm test
```

## Raspberry Pi 部署

在开发机构建前端，将 `dist/`、`templates/`、`agent_mcp/`、根目录所有 Python 模块、`requirements.txt`、`deploy/` 复制到 Pi 的 `~/.local/share/labtender/`。在 Pi 上执行以下步骤。为设备保留稳定的局域网地址。接入 Bambu 打印机时，确认其支持局域网 MQTT。

```sh
cd ~/.local/share/labtender
umask 077
python3.13 -m venv venv
venv/bin/pip install -r requirements.txt
mkdir -p ~/.config/labtender ~/.config/systemd/user
cp -n deploy/example.json ~/.config/labtender/config.json
```

在 Pi 编辑私有配置。填写实际网卡、受信 IPv4 网段、允许的主机名和设备列表。每台设备配置唯一 ID、局域网 IPv4、名称和模板 ID。仅 Bambu 设备需要序列号和访问码。接入这类设备时，从自己的 Bambu Studio 资源目录复制 `cert/printer.cer` 到 `~/.config/labtender/printer.cer`。不要将私有配置或证书提交至 Git。更新配置后重启服务。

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

局域网通过 Pi 的 IPv4 或配置中的主机名访问 8080 端口。网段内免登录，任何获准访问者都能看到任务名、设备状态和摄像头画面。HTTP 本身没有加密，仅适合可信网络。请勿配置公网端口转发、Funnel、反向代理或转发请求的本机服务。

使用 Tailscale 时直接访问 Pi 的 Tailscale IPv4。每 10 秒从本机 Tailscale 获取同一账户下未打标签的节点地址，查询失败时拒绝该通道。不要通过子网转发或 NAT 代理访问，否则无法按原始设备身份判断。服务已禁用代理头。未开启跨域访问。

## 设备管理

新服务入口为 `serve.py`，升级 0.1 时保留私有配置，替换 systemd 单元，重新加载并重启。缺少型号的早期 A1 和 X2D 配置从原始名称推断，首次保存时写回。新增配置请从空的 `devices` 数组开始，或替换示例。Pi 需安装 FFmpeg 和提供 ipptool 及测试文件的 cups-ipp-utils。

在 Pi 私有配置的顶层加入 `"lan_management": true` 并重启服务后，可信局域网内的用户可从桌面侧栏「设置」或手机顶部齿轮直接管理设备，也可打开 `/#settings`。该开关默认关闭。启用后整个配置网段内的用户都能查询设备地址与序列号、测试连接、添加、修改、停用和移除设备。已保存的访问码不会返回浏览器。HTTP 传输不加密，建议通过 SSH 隧道输入新访问码。通过 Tailscale 地址访问看板时仍然只读。

也可在受信电脑上运行 `ssh -N -L 127.0.0.1:8081:127.0.0.1:8081 pi`，保持终端打开，访问 http://127.0.0.1:8081 。独立管理端口仅监听 IPv4 回环地址，信任 Pi 本机用户和隧道客户端。不要把隧道绑定到外网。管理服务在 `/manage/devices` 返回配置摘要，修改使用同源 JSON POST 和版本校验。留空访问码保留原值。测试已配置相机的 3D 打印机会请求一帧画面。保存地址和凭据前需成功读取遥测。停用保留配置，移除删除本机记录，均不改变设备本身。

- A1 使用 AMS Lite，不显示余量。X2D 仅在设备报告有效余量且标记可识别料卷时显示估计值。
- 打开 3D 打印机详情后自动连接现场画面。A1 使用 TLS JPEG 连续流，按相机实际出图速度更新。X2D 通过 RTSPS 读取 H.264，Pi 用 FFmpeg 直接封装为分段 MP4，按实测的 30 fps 输入处理。浏览器需支持 H.264 和 MediaSource 或 ManagedMediaSource。播放使用原看板的 HTTP 连接，不需要额外端口。
- 点击现场画面可全屏查看。用滚轮、双指或底部按钮缩放，放大后可拖动画面。点倍率还原，按 Esc 退出。桌面左栏显示打印任务，右栏从上到下显示现场画面、温度和耗材。手机上先显示现场画面，再显示任务、温度和耗材。展开任务才加载切片预览。界面遵循系统的减少动态效果设置。
- 相机证书须与已校验的 MQTT 设备匹配。多人查看同一设备时共享上游连接，全屏缩放复用同一画面。页面隐藏或离开详情时断开，恢复可见时重连。Pi 只在内存中短暂缓冲，不录像。受网络和播放器缓冲影响，预览存在延迟。
- Smart 2 Pro 每 15 秒调用一次 IPP Get-Printer-Attributes。同步查询 IPP Get-Jobs 的未结束和已结束任务。仅报告色带读数和介质规格，不估算剩余张数。
- Makera CNC 仅监听 UDP 3333，按配置的源 IPv4 和报文中的地址匹配，10 秒无有效广播显示离线。广播未认证，仅作状态参考。不连接控制服务，不推断加工进度。

## 设备模板

在「设置 → 设备模板」选一款设备，可以查看构成这份模板的协议、采集配置、数据映射和面板。「查看 JSON」展示实际导出的完整定义。内置文件保存在 [templates/](templates/)，和自己新建的模板走同一套校验、适配器和界面。内置文件只读，可直接复制修改。

### 从空白重建一台 A1

1. 点「新建模板」，选「Bambu LAN」，填一个新名称，设备型号填 `A1`。想一步填好可点「载入内置配置」旁的型号。
2. 相机选 TLS JPEG，切片读取与归档选 FTPS。保留开放式、单喷嘴、无腔体温度、模型与热端风扇。
3. 供料选 AMS Lite，外置料架选「按识别信息入库」。AMS Lite 的固定余量不可信，余量和温湿度均不开启。
4. 保留三个详情面板和默认的 12 个打印数值映射。同型号下展开差异表可逐项比较。显示“除名称外，配置与内置 Bambu Lab A1 一致”后，保存并导出，与 [A1 定义](templates/bambu-a1.json) 对照。
5. 点「用此模板添加设备」，填写每台设备自己的名称、IP 和连接信息，测试连接并保存。已有 A1 可在设备管理里直接改选兼容的模板，不需要重新添加。模板相同只说明采集规则一致，真实硬件仍须支持对应协议。

### 四类协议如何组成模板

| 协议 | 可调整的配置 | 实际定义 |
| --- | --- | --- |
| Bambu LAN | TLS JPEG 或 RTSPS、FTPS 或内部切片、喷嘴、腔体、风扇、供料、余量来源、外置料架、数值字段和详情面板 | [A1](templates/bambu-a1.json) · [X2D](templates/bambu-x2d.json) |
| IPP | 用设备的 MFG 和 MDL 校验身份，配置读取间隔、任务记录、色带入库和详情面板 | [Smart 2 Pro](templates/princiao-smart-2-pro.json) |
| UDP 广播 | 监听 UDP 3333 的 UTF-8 逗号分隔消息，指定总列数、名称列、地址列、端口列、状态列和离线秒数。列号从 1 开始 | [Makera CNC](templates/makera-cnc.json) |
| HTTP JSON | 设备分类、间隔、字段顺序、名称、路径和单位 | [环境温湿度](examples/environment.json) |

Bambu LAN 的「打印数据映射」从 MQTT 上报的 `print` 对象读取一级数值字段。例如把进度从 `mc_percent` 改成 `progress_pct` 后，实时进度和任务历史均按新字段读取。只映射经确认含义与单位一致的字段。状态、诊断、身份、文件名和复杂的 AMS 结构由适配器解析。隐藏面板只影响布局，选择「不接入」或「不读取切片」才会停止对应读取。历史记录仍保留。

### 复用、导入和保护

- 导出仅包含模板定义。地址、序列号、访问码、证书、实例路径、示例数据与记录不会自动写入。名称、型号、厂商和映射字段会随文件分享，分享前请检查内容。
- 导入先验证并打开独立草稿。保存前不会写配置或连接设备。重名时建议副本名，原模板不变。
- 共享模板保存前会显示关联数量。已分配的硬件模板锁定协议、型号、采集选项和数值映射。变更读取方式时，先复制，再在设备管理中改选相同协议、型号和厂商的模板并验证连接。通用 HTTP JSON 的字段、分类和读取间隔可同步更新。已停用的设备也计入关联数，仍有关联时不能删除。
- 仅能在所属节点管理模板。模板指定的读数会出现在看板和只读 API，勿映射敏感信息。

### 不连接真机试用

1. 在本地模拟模式打开「设置 → 设备模板」，导入[环境温湿度示例](examples/environment.json)，或新建并选用「HTTP JSON」。
2. 展开「用示例 JSON 预览」，点击「填入示例」再点「预览字段」。示例只发送给当前节点解析，不保存到模板。示例中的温度为 24.6 °C，湿度为 53%。
3. 保存后点「用此模板添加设备」。在模拟模式下可填写示例地址 `192.168.1.166`，端口 `80`，路径 `/status`，测试并保存。在侧栏「环境监测」查看结果。模拟设备使用固定的示例响应，重启模拟服务即清空。

### HTTP JSON 的读取范围

通用模板支持 1 至 12 项，间隔为 5 至 3600 整数秒。字段路径最多 10 层，用点分隔键名和从 0 开始的数组下标，例如 `sensors.0.value`。只提取数字、布尔值和最多 80 个可显示字符的文本。总览显示前三项，详情列出全部。缺失的值显示为「—」。首次添加须至少匹配一个有效字段。后续读取失败会清空实时数值并保留上次成功时间。通用读数不会写入打印历史或耗材库。

请先根据设备文档确认该路径只读。Pi 仅向配置网段内的私有 IPv4 发送 HTTP GET，排除节点自身、回环、链路本地、网络和广播地址。同一通用网关可用不同端口或路径接入多台设备。端口和相对路径按设备填写，仅支持简单路径，不支持认证、查询参数、代理、重定向或压缩响应。响应须在 5 秒内返回状态码 200 和不超过 64 KiB 的 UTF-8 JSON。HTTP 未加密。只有只读接口、返回内容和访问者都可信时才应使用。

### 扩展与升级

模板文件使用 `schemaVersion: 2`。每份定义直接指定 `driver` 和这个协议需要的参数。v1 文件和旧配置在读取时展开为等价的 v2 定义，保留已有面板选择。用户模板位于私有 `config.json` 的 `templates` 中，设备通过 `templateId` 引用。没有模板 ID 的旧配置按型号匹配内置模板。启动时不会改写私有配置。保存后保留原设备 ID、凭据、任务、切片、耗材和节点标识。升级时请同时更新 `templates/`、Python 文件与前端，并刷新已打开的管理页。

协议固定的端口、身份校验、解析器和只读操作由本机代码提供。模板不能执行用户代码。接入全新协议时，在 [protocols.py](protocols.py) 描述表单与规则，在 [device_templates.py](device_templates.py) 校验和解析模板，在 [device_adapters.py](device_adapters.py) 注册采集与连接测试。内置型号不应有独立的运行分支。

管理接口 `GET /manage/devices` 返回 `profiles`、`templates`、设备摘要和共享配置版本。模板操作使用 `POST /manage/templates/preview`、`save` 和 `remove`，与设备管理使用相同的源、管理头和 `version` 校验。预览与保存提交 `definition`，预览时可附上 `sample` JSON 文本。更新与删除指定本地 `id`，新增时省略 ID。版本冲突返回 409。

## 看板外观与主机状态

「设置 → 看板外观」里的显示模式可选跟随系统、深色或浅色，默认为跟随系统。选择前可对照小图预览。偏好仅保存在当前浏览器。只读用户也可在设置中切换显示模式。

设备状态同时使用文字和颜色。蓝色表示打印或准备中，青绿色表示就绪、空闲或已完成。正常暂停和取消使用灰色，离线和过期数据使用琥珀色，故障使用红色。若暂停时同时上报异常，卡片会保留具体原因。

在有管理权限的「设置 → 看板外观」中可修改左上角名称、上传 Logo、预览和恢复默认。保存后所有看板同步更新。浏览器将图片转换为 128 × 128 像素，Pi 只保存转换后的 PNG 和名称。这里的名称和 Logo 也代表工作室。

## 节点管理

在「设置 → 节点管理」查看本机硬件、资源、运行时间、最近上报和设备统计。手机先选择节点。节点页可见时每 3 秒读取一次，连接中断时标明数据已过期。设备异常数为在线设备中报告错误、失败、停止或拒收任务的设备数，停用设备单列。

所有获准访问看板的用户均可查看节点健康状态。仅本机管理入口及已启用管理的受信局域网提供主机名、网络地址和名称编辑。管理端通过 `GET /manage/nodes` 读取详情，向 `POST /manage/node` 提交本地 nodeId、当前 revision、locationName 和 name。名称各限 1 至 40 个可显示字符。提交须遵守现有同源 JSON 和 X-Labtender 管理头要求。版本冲突返回 409，异地目标返回 403。

首次启动会在运行账户的 `~/.config/labtender/node.json` 创建工作室、地点、节点三个 UUID。默认名称为「本地工作室」和「节点 01」，改名和重启保留 ID。迁移同一台节点请保留此文件，新节点不要复制该文件。设备、耗材、色带和任务记录返回 studioId、locationId 和 nodeId，旧数据读取时补充来源，不改变已有 ID 或存储内容。

此版本只提供独立节点，不自动发现或连接其他地点。未来组网时，主节点协调成员和工作室配置，各地看板按来源节点读取设备和记录，凭据、设备修改和名称编辑留在所属节点。节点 ID 仅供标识，不能用作授权凭据。

## 耗材库

点击侧栏的设备类型打开分类总览（`/#type/3d`、`/#type/photo`、`/#type/cnc`）。右侧箭头独立展开和收起设备列表，浏览器会记住各组的折叠状态。手机点左上角菜单打开同一导航。

打开 `/#materials` 查看线材和照片打印机色带，可按「全部」「3D 打印机」「照片打印机」切换，再按材料类型筛选、按系列展开。自启用起，Pi 自动记录已识别的线材，不回填此前未保存的读数。色带单独分组，按有有效上报的设备计数，同一台换带后更新原记录。设备离线或读数无效时保留最后一次上报和时间。线材优先使用耗材 UUID，其次使用标签 UID，通过摘要识别同一卷，不在 API 或记录文件保留原始标签。没有可用标签时按设备、槽位、规格及颜色归类，X2D 外置槽仅在设备详情展示手动配置，不新增耗材记录。此前无标签且无余量估算的 X2D 外置配置从列表和计数中排除，保留私有文件中的原记录。历史表示当前未识别到，不能据此判断是否用完。

`firstSeen` 和 `lastSeen` 表示首次和最近识别。仅受支持的 X2D AMS 有效上报会更新 `remaining`、`remainingAt` 和 `remainingSource`。同一卷转到 A1 时保留最后一次可靠估算、时间和来源，无可靠估算时为 null。估算不根据任务用量推算。

运行账户私有文件 `~/.config/labtender/materials.json` 独立于设备配置。新增、位置或余量变化会及时保存，仅时间变动时最多每五分钟落盘一次，正常退出时保存。断电可能丢失最近尚未落盘的时间变化。前端每 10 秒刷新，也可以手动刷新。

## 设备参数

3D 打印机的进度旁显示设备上报的速度档位和倍率，不推算喷头瞬时速度。展开当前任务可查看文件详情。温度卡显示喷嘴规格、风扇档位、AMS 环境读数以及换料、录像、升级等动态状态。侧栏显示 Wi-Fi，灯光和分辨率叠加在现场画面顶部。系统开启减少透明度或增强对比度时，工具栏单独显示在画面上方。机内录像开关来自打印机，Labtender 不录制画面。风扇按设备档位展示，AMS Lite 不显示温湿度。仅在可核实的换料阶段显示子步骤，维护信息以设备健康提示为准，不计算保养日期。

公开设备数据的 `readings` 仅含筛选和规范化后的读数。未上报或无法确定的参数省略。字段映射参考 [Bambu Studio](https://github.com/bambulab/BambuStudio/blob/master/src/slic3r/GUI/DeviceManager.cpp)、[Bambu Printer Manager 协议参考](https://synman.github.io/bambu-printer-manager/mqtt-protocol-reference/)、[AMS 字段资料](https://github.com/ClusterM/open-bamboo-networking/blob/master/research/12.01.03-fields-ams.md) 与 [Bambuddy](https://github.com/maziggy/bambuddy/blob/main/backend/app/services/bambu_mqtt.py)。

## 打印任务

3D 打印机的 `PAUSE` 表示任务仍在进行。根据 [Bambu Studio 打印阶段](https://github.com/bambulab/BambuStudio/blob/master/src/slic3r/GUI/DeviceManager.cpp#L120-L194)，阶段 5 和 30 显示「G-code 暂停」，16 显示「手动暂停」。[093 码表](https://github.com/bambulab/BambuStudio/blob/master/resources/hms/hms_zh-cn_093.json)和 [31B 码表](https://github.com/bambulab/BambuStudio/blob/master/resources/hms/hms_zh-cn_31B.json)对 `03008001`、`03008013` 的描述相反。只有这两个码而没有明确阶段时显示「已暂停」。以上正常暂停在没有独立告警时不计入「需关注」。缺料等故障和 HMS 告警保留，已知错误显示中文含义和原码，未收录的保留原码。固件上报 `FAILED` 并带 `0300400C` 表示任务已取消。历史接口也对旧记录按此规则解读，不更改其原始结果。

取消通知可以先于或晚于结束状态。若打印中先收到取消码又清零，只在随后 5 秒内对同一任务匹配结束状态。收到明确的取消通知后，总览显示「已取消」，同一次任务的无原因失败记录会同步更正。重连时只核对最近一次任务，有任务 ID 时要求匹配，否则只在 45 秒内核对相同的任务名、当前层和总层数。单凭文件名、降温或清零无法判定取消。设备回到空闲后，取消结果仅保留在打印历史中。

正常暂停时，设备快照的 `pauseReason` 可为 `gcode`、`manual` 或 `requested`（来源未区分）。如有对应的暂停或取消提示码，快照用 `statusCode` 表示。历史任务的可选 `lastPause` 记录最近一次观察到的暂停，包括时间 `at`、层号 `layer`、原因 `reason` 和提示码 `code`。不从切片指令推断实际发生的暂停。

每台 3D 打印机的详情页为每条任务单独显示一张卡片。当前任务置顶，下面按首次记录顺序倒序显示历史任务，展开查看最后进度、层数、异常和已读到的切片摘要。展开另一条历史任务会收起上一条，当前任务可独立展开。Pi 持续记录，无需打开网页。仅从启用后观察到的进行中任务开始，不补录旧文件。「首次记录」可能晚于实际开打时间。完成、失败和取消以设备上报为准。断线时待确认，直接回到空闲或换单而未上报结果时记为结果未知。如果设备不提供有效任务编号，断线期间连续重打同名文件可能无法区分。

照片打印机的任务列表同时显示当前任务、排队任务和历史记录。首次连接时导入设备仍保留的结束记录，之后按设备和任务 UUID 摘要去重（缺少 UUID 时使用任务号和创建时刻）。同名重打分别记录。任务状态按 [IPP job-state](https://www.rfc-editor.org/rfc/rfc8011.html#section-5.3.7) 映射，成功读取列表但任务消失时先记为结果未知，若稍后读到结束记录再更新。时间依据打印机运行时长换算，缺失时使用观察时间。打印机清除历史前未采集到的任务无法补回。看板访问者可见任务名、文件格式、时间与状态，Pi 不下载照片，不记录提交者。设备快照中的 `photoJobs` 列出未结束任务，`jobsError` 表示任务读取失败。历史接口的照片记录包含 `format`（MIME 类型，空字符串表示未上报）。

记录保存在运行账户的 `~/.config/labtender/print-history.sqlite3`，不自动过期。看板访问者可以通过 `GET /api/v1/print-history?device=a1&limit=10` 读取摘要。省略 device 查询所有设备，q 可按任务名或设备名搜索。返回 items、more 和写入错误标记 error，下一页传入最后一条的 id 作为 before。时间均为 Unix 秒。模拟模式仅使用内存中的示例记录。

### 切片归档与预览

总览按需请求当前任务缩略图。点击 3D 打印机卡片可查看温度、耗材和现场画面。打开 3D 打印机后，「打印任务」中的文件详情默认收起，点击任务行查看模型图、俯视图和切片估算。逐层路径支持拖动旋转、缩放、单层和跳到当前层。路径仅用于观察，按常见 Bambu 挤出指令近似绘制，不模拟固件动作。估算用量不代表实际耗材余量。

Pi 使用已验证的打印机身份和现有访问码。A1 从隐式 FTPS 读取根目录同名切片，X2D 通过局域网文件接口读取内置存储同名历史文件。无需 Mac、云端或同步目录。Pi 在观察到当前打印任务时自动读取并归档可校验的切片包，无需打开网页。原文件按 SHA-256 去重，与任务 ID 和盘号关联，保存在同一私有 SQLite 库中，不自动清理。缺少封面仍可保存。打印机上已移除或未成功读取的文件不会凭空补录。

切片预览底部的色点来自所选盘的切片耗材记录，悬停可查看材料、颜色与预计克数。取消的任务也显示切片计划用量，不能据此确定实际消耗。

历史记录中的 `archived` 表示是否已归档。通过 `/api/v1/print-history/{id}/archive` 获取文件信息，追加 `/cover`、`/top`、`/paths` 或 `/download` 获取模型图、俯视图、逐层路径或原文件。离线和服务重启后仍可读取。能查看看板的客户端也可下载归档原文件，其中可能含有模型、切片配置和打印指令，请仅在可信网络使用。接口不接受任意文件路径，无上传或控制功能。

切片包上限 24 MiB，逐层路径要求解压后的单盘 G-code 不超过 32 MiB。多盘任务必须能识别当前盘。文件不可用、过大、匹配失败或格式不支持时保留状态和现场画面。首次下载和生成路径可能需要数秒，失败后等待 30 秒再试。

## 智能体

在 Codex 桌面端的插件来源中添加 GitHub 仓库 `EkilyHQ/labtender`，安装「Ekily Lab → Labtender」，然后运行「设置」。填写看板地址并选择权限即可。详见 [插件安装与权限](plugins/labtender/README.md)。插件负责 Skill、连接配置和本机上传。MCP 服务运行在看板上，复用看板端口。

在「设置 → 智能体」里可复制只读直连命令，或为 Codex CLI、Claude Code 下载本机上传工具。Streamable HTTP 地址为 `http://lab.local:8080/mcp`，请替换为实际看板地址。仅限可信局域网。排队和开印沿用看板管理权限，每次开印都须本人在客户端单独确认。升级 0.3.0 插件前先更新看板和依赖。详见 [MCP 部署与连接](labtender-mcp/README.md)。

开启局域网管理也会开放任务预检、排队和打印接口。局域网内有管理权限的其他用户可以独立发起打印，插件里的权限选择只约束当前客户端。请仅在受信网络使用，并核对切片来源。上传照片会将原文件传至看板，由看板完成排版。

## 只读 API

能访问看板的 Codex 环境可以直接用 HTTP 查询数据，例如 `curl -fsS http://lab.local:8080/api/v1/overview`。请将 lab.local 替换为已配置的主机名或 Pi 地址。

| GET | 响应 |
| --- | --- |
| /healthz | 采集循环健康状态与在线设备数 |
| /api/v1/studio | 工作室 ID、名称、Logo 和外观版本 |
| /api/v1/locations | 本机所属地点列表 |
| /api/v1/nodes | 节点列表及健康状态，不含网络地址 |
| /api/v1/nodes/{nodeId} | 指定节点详情，未知 ID 返回 404 |
| /api/v1/branding | 看板名称、Logo 和版本标识 |
| /api/v1/access | 当前连接是否可在看板内管理设备 |
| /api/v1/overview | 全部设备、主机状态、采样时间、模拟标志 |
| /api/v1/devices | 设备列表，含 `templateId`、`templateName`、详情面板和适用的硬件能力。通用设备带 `categoryId`、`categoryLabel` 和 `metrics`，每项包含 `label`、`value` 和 `unit` |
| /api/v1/devices/{id} | 单设备，未知 ID 返回 404 |
| /api/v1/devices/{id}/live | 仅适用在线 3D 打印机，A1 默认返回 multipart MJPEG，网页以 `Accept: application/octet-stream` 获取同样的分帧字节以兼容 WebKit，X2D 返回分段 video/mp4 |
| /api/v1/devices/{id}/snapshot | 按需 JPEG，采集时间见 X-Captured-At，仅适用 3D 打印机 |
| /api/v1/devices/{id}/job/{jobId} | 用总览中当前设备的 jobId 获取文件名、盘号、大小、摘要与可用的切片估算 |
| /api/v1/devices/{id}/job/{jobId}/cover | 模型图 |
| /api/v1/devices/{id}/job/{jobId}/top | 俯视图（可选） |
| /api/v1/devices/{id}/job/{jobId}/paths | 按需生成的预览路径数据，供内置查看器使用 |
| /api/v1/materials | 线材 `items` 与照片打印机色带 `ribbons` 分开返回，含最近读数、时间和来源 |
| /api/v1/system | CPU、温度、内存、磁盘和运行时间 |
| /api/v1/events | SSE，每次发送完整总览 JSON |
| /openapi.json | FastAPI 接口说明 |

时间戳为 Unix 秒，剩余时长为分钟，温度为摄氏度。未报告的数值使用 null。3D 打印机断开或超过 45 秒没有新遥测时清除实时读数，保留最近接收时间。没有报告材料的槽位显示未知。不能根据未报告的余量判断耗材已用尽。

MIT © Ekily

旧版打印机 CA 可能缺少 keyUsage 扩展。若 Python 3.13 因此拒绝连接，可在该设备配置中填写 `certificate_sha256`，值为经独立可信渠道验证的设备叶证书 DER 字节的 SHA-256 小写十六进制摘要。此模式使用常规证书链校验，并同时检查序列号与设备指纹。证书更换后需重新核实指纹。不要直接信任未经验证的网络证书。
