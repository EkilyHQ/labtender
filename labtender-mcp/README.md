# Labtender MCP

看板在现有端口的 `/mcp` 提供 Streamable HTTP 服务。设备查询、工具定义、预检、照片排版、打印计划、队列和开印请求都在看板进程内执行。客户端无需保存打印机访问码。

## 升级看板

正式版本优先按[主机说明](../deploy/README.md)升级。插件提供专门的部署技能，客户端设置依旧只连接已有看板。以下步骤适用于手动部署。

先将 `agent_mcp/`、根目录 Python 文件、`requirements.txt` 及构建后的 `dist/` 一并部署。用看板的 Python 3.13 虚拟环境执行 `venv/bin/pip install -r requirements.txt` 并重启看板服务。无需新增监听端口。0.3.x 及以上插件需要这个服务。四项队列管理工具请配套使用 0.22.0 及以上看板和 0.5.0 及以上插件。旧看板请先升级，原有看板地址和权限设置可继续使用。升级前结束待确认的操作，重启后重新预检。

## Codex 桌面端

在插件来源中添加 GitHub 仓库 `EkilyHQ/labtender`，从「Ekily Lab」安装 Labtender。安装后运行「设置」或在会话里说「请用 Labtender 配置看板连接」。在表单里填写地址、选择权限即可，不需要执行下面的命令。详见 [插件说明](../plugins/labtender/README.md)。

插件中的本地连接工具通过 stdio 和客户端交互，自动连接所选看板的 `/mcp`，转交工具清单、调用、结果和确认表单。仅当需要上传时才读取用户指定的本机文件。可排队或可开印时，默认目录是 `~/Labtender`。

## 只读直连

支持 Streamable HTTP 的客户端可以直接使用 `http://lab.local:8080/mcp`，无需插件或本地安装包。请将示例地址换成看板的 .local 名称或内网 IPv4 地址。同一客户端只注册一次 Labtender。

```sh
# Codex CLI
codex mcp add labtender --url http://lab.local:8080/mcp

# Claude Code
claude mcp add --scope user --transport http labtender http://lab.local:8080/mcp
```

## 带本机上传的命令行连接

在看板「选项 → 智能体」选择客户端和权限后复制命令。在 Mac 或 Linux 电脑上准备 Python 3.11 或更高版本，将可信看板提供的 ZIP 保存在下载目录。以下示例给 Codex CLI 配置排队权限，给 Claude Code 配置可开印权限。已注册的用户可只更新本机连接工具，保留原命令。

```sh
python3 -m venv "$HOME/.local/share/labtender-mcp"
"$HOME/.local/share/labtender-mcp/bin/python" -m pip install --upgrade "$HOME/Downloads/labtender-mcp.zip"
mkdir -p "$HOME/Labtender"

codex mcp add labtender -- "$HOME/.local/share/labtender-mcp/bin/labtender-mcp" --url http://lab.local:8080 --mode queue --root "$HOME/Labtender"
claude mcp add --scope user --transport stdio labtender -- "$HOME/.local/share/labtender-mcp/bin/labtender-mcp" --url http://lab.local:8080 --mode print --root "$HOME/Labtender"
```

## 权限和传输

- 沿用看板的受信网络、主机名和局域网管理策略，模拟看板仅可读。仅用于可信局域网。当前 HTTP 连接无传输加密，也不提供用户登录。不要公开端口或通过反向代理绕过网络检查。
- 直连默认只读。连接工具在每次请求中附带 `X-Labtender-Mode`，可选 `read`、`queue`、`print`。这是该客户端的权限上限。已拥有局域网管理权限的其他客户端仍可独立选择自己的权限。模式、来源或地址改变需重新连接。
- 看板使用 [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)。每个会话有独立的计划和暂存。会话空闲 15 分钟后失效，查询可重连，写操作不会自动重试。开印使用 [MCP 表单](https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation)，模型参数不能代替用户确认。只连接能将表单交给本人审核的客户端。
- 本机连接工具把 `prepare_job` 的 `file_path` 换成一次性的 `upload_id`。它用当前 MCP 会话向 `POST /mcp/uploads` 发送二进制文件，带 `Mcp-Session-Id`、模式、`X-Labtender-Device`、百分号编码的 `X-Labtender-Filename`（仅文件名）、`X-Labtender-Sha256`、`Content-Type: application/octet-stream` 和文件长度。上传编号绑定当前设备及会话，60 秒有效。看板不接受电脑路径。仅需历史或队首任务时无需上传。

## 验证与使用

重启客户端并打开新会话，发送「用 Labtender 列出设备和在线状态，只查询，不发送任务。」核对设备名、`demo`、`mode`、`management` 和 `confirmationForm`。看板管理权限和客户端权限同时生效。仅希望查询时保持 `read`。

| 权限 | 增加的工具 | 用途 |
| --- | --- | --- |
| `read`，默认 | `list_devices`、`get_device_status`、`get_materials`、`get_job_status`、`get_print_history`、`get_snapshot` | 查询设备、槽位、任务和历史。仅按用户要求取一张现场图 |
| `queue` | `prepare_job`、`discard_job`、`enqueue_job` | 预检照片或 3D 切片、释放预检、将 3D 任务加入队尾。排队不会自动开印 |
| `queue` | `remove_queue_item`、`reorder_queue`、`replace_queue_item`、`move_queue_item` | 经用户授权管理尚未开印的任务，使用队列版本保护并发编辑 |
| `print` | `start_job` | 通过客户端确认表单后，在原看板管理权限内发起一次打印 |

1. 先按 `list_devices` 返回的 ID 选择设备。`prepare_job` 的来源三选一，传绝对文件路径 `file_path`、已归档的 3D 历史记录 `record`，或当前队首的 `entry`。预检本地文件会将文件传至看板。独立安装时，未指定 `--root` 不允许上传。每个 `--root` 只开放一个专用文件夹，可重复指定。单个普通文件上限 24 MiB，拒绝符号链接。
2. 3D 使用已切片的 3MF，多盘时指定 `plate`。先展示预览，核对机型、打印盘、板型、喷嘴和材料。按 `filaments` 返回的顺序核对 `choices[].id`，原色缺失时请用户确认同材质替代槽位。照片支持 JPEG、PNG 或 WebP。`fit=contain` 完整留白，`fit=cover` 居中裁切。核对实际相纸和预览，每次一张。
3. `plan_id` 仅在本次连接内有效，有效期最多 175 秒。只预检或取消时调用 `discard_job`。排队时调用一次 `enqueue_job` 并核对位置。队首准备开印时重新预检。
4. 只有明确获准且 `canStart` 为真时才调用 `start_job`。3D 按上述顺序提供 `slots`，照片省略。确认表单由客户端展示，3D 还需现场确认清板。未勾选、客户端不支持、超时、拒绝或校验失败时不会发送。禁止代替用户确认或改走直连。
5. `accepted` 表示已接收，`started` 表示已启动。继续通过 `get_job_status` 和任务历史核对实际进度。回执不明或连接中断时只读核查，避免重复提交。实物质量需另行验收。

3D 任务由 Labtender 统一核对打印板。开启该设备的「保存清床照片」后，确认表单会说明留存安排。MCP 预检和入队不拍照，只有本人确认开印后看板才会为本次核对尝试拍照。照片进入待标注列表，新照片会在直接配对的兼容工作室主机上共享和备份。关闭后停止新采集，已有照片保留。升级前的旧采集开关暂停，旧照片只在本机可见。照片不会传给 MCP 客户端，标注不授予开印权限。

### 打印期间排查发送失败

用 `list_devices` 和 `get_job_status` 核对连接、设备、当前任务和队列。查看上次 `start_job` 的结果和同一时间的看板日志，不要为排查而提交测试任务。可以在独立测试环境运行 `python -B -m unittest discover -s tests -p test_transfer.py`（从项目根目录），使用模拟传输验证超时和完整性校验。

- `status=rejected` 且 `sent=false` 的传输错误表示开印指令未发出。通过 `stage` 和 `reason` 区分写入、回读、过期与文件不一致。排队任务仍在队首，设备上可能有文件副本。后续开印须重新预检并由本人确认。
- `status=uncertain`、无明确原因的 HTTP 502 或中途断线时，只读核对任务和历史记录，禁止自动重发。

插件提供通用操作说明。已安装的 `bambu-print-trials` 负责 Bambu 试打时的切片、材料、首层和实物核对。安装包不包含私有材料记录、设备地址或访问码。现场图、任务名和预览会进入当前智能体会话，使用前请核对客户端的数据处理设置。

## 本地验证

在仓库根目录执行 `python3 labtender-mcp/package.py` 生成 `dist/assets/labtender-mcp.zip`。在装有看板依赖的独立测试环境中运行以下命令。测试使用本机模拟设备和临时数据库，不连接真实打印机。

```sh
python -m pip install -r requirements.txt dist/assets/labtender-mcp.zip
python -m unittest discover -s labtender-mcp/tests
```

## 修改排队任务

四个工具都需要看板管理权限和 `queue` 或 `print`。只在用户指定任务和操作后执行。先查 `list_devices` 和涉及设备的 `get_job_status`，记录 `printQueue.revision`、`items[].id`、`sha256`、`plate` 及原位置。示例参数只作示意，ID 和版本必须来自最新读取。

| 工具 | 参数示例 | 结果 |
| --- | --- | --- |
| `remove_queue_item` | `{"device":"p1","revision":7,"entry":21}` | 移除指定 ID，可能释放此队列项独有的切片 |
| `reorder_queue` | `{"device":"p1","revision":7,"entries":[23,21,22]}` | 提交全量 ID 排列，每项恰好出现一次 |
| `replace_queue_item` | `{"device":"p1","revision":7,"entry":21,"plan_id":"…"}` | 原位换成新 ID。先在同一会话对同一台设备用 `prepare_job` 预检新文件或归档，核对哈希、盘号和 `canQueue` |
| `move_queue_item` | `{"device":"p1","revision":7,"entry":21,"target_device":"p2","target_revision":4}` | 重新检查兼容性，转到同一管理主机的另一台打印机队尾，返回两条队列 |

替换和转移在主机的同一数据库事务内写入、回读校验并移除旧项。跨主机没有这样的事务，不要拆成两次写操作。需要跨节点使用同一文件时可在共享文件页选择目标主机并重新预检，原队列保持不变。回执中的 `queue` 和转移的 `targetQueue` 都是完整新状态。版本冲突、回执丢失或超时时，先只读复查相关队列，核对 ID、位置、哈希和盘号，不要自动重放、补单或移除同名项。以上操作不会启动或中断打印。

通过校验的 3MF 在暂存期内也会显示给直接配对的工作室主机。加入前请核对成员及两端管理权限。清床确认和开印授权始终独立。

## 工作室路由

插件 0.6.0 使用已配置的可信看板作为回退入口。每次操作前通过 `/mcp/route` 的一次性随机挑战核验本机与该看板的直接配对。双方管理访问可用时优先使用本机 127.0.0.1:8080，继承原权限模式和上传目录。验证失败或旧版不支持时回到指定看板。验证需要指定看板在线。显式 CLI 地址和直接 HTTP 客户端固定入口。旧版主机或中继不支持新路径时，请升级相关节点，不得改用同名设备。

先用 `list_devices` 查 entryNode、sharedNodes 和设备。完整 ID 为 `@主机ID:设备ID`，保留 connections 和 alternateOf 用于识别同一实体的多个入口。队列、历史和任务属于原主机。先用完整 ID 调 `get_job_status`，按最新 revision 和条目 ID 操作。转移仅限同一归属主机。切换后预检仍绑定原会话，原会话消失就重新预检。开印始终要求本人清床确认。写回执不明时只读核对原队列和任务，转移核对双方，不自动重发。

- `list_files` 分页读取入口文件库。通过 `node` 可单查指定主机。使用 `prepare_job` 的 sha256、plate 和目标设备预检已切片原件，跨入口时加 source_node 指定原件所在节点。
- `get_compute` 查看调度主机可用的插件和任务，可传 node。仅在用户明确要求切片后，使用可排队或可开印权限调用 `slice_file`。传文件归属节点 node、32 位小写十六进制任务 id、sha256、plate、provider、model、diameter、bed、material。例如 bambu-studio、A1、0.4、textured、source，实际以工作节点预设为准。只用已启用的切片插件。按返回的 coordinator 调用 `get_compute(node=coordinator)`，就绪后以 compute_id 和 source_node=coordinator 预检。切片、排队、开印分别授权。
