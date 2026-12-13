# labtender-mcp

在运行智能体的电脑上启动本地 stdio 服务，连接同一个受信局域网内的 Labtender 看板。Pi 继续负责设备连接、文件检查、排队和发送。客户端无需保存打印机访问码，不会增加面向局域网的 MCP 端口。

## Codex 桌面端

在插件来源中添加 GitHub 仓库 `EkilyHQ/labtender`，从「Ekily Lab」安装 Labtender。安装后运行「设置」或在会话里说「请用 Labtender 配置看板连接」。在表单里填写地址、选择权限即可，不需要执行下面的命令。详见 [插件说明](../plugins/labtender/README.md)。

## 独立 MCP 安装

Codex CLI 和 Claude Code 可以直接注册此服务。同一客户端只用一种连接方式。打开看板「设置 → 智能体」，选客户端和权限后复制命令。在 macOS 或 Linux 上准备 Python 3.11 或更高版本。首次安装依赖需要网络。请确认看板来源可信，将下载的 ZIP 保存在下载目录，不要解压。

```sh
python3 -m venv "$HOME/.local/share/labtender-mcp" &&
"$HOME/.local/share/labtender-mcp/bin/python" -m pip install --upgrade "$HOME/Downloads/labtender-mcp.zip"
```

下面用 `http://lab.local:8080` 举例。换成当前看板的 .local 网址或内网 IPv4 地址。只连接受信网络中的 HTTP 看板。不支持公网站点、代理转发、重定向或带凭据的 URL。

### 直接连接 MCP

未使用插件的 [Codex CLI](https://developers.openai.com/codex/mcp/) 可直接注册。

```sh
codex mcp add labtender -- "$HOME/.local/share/labtender-mcp/bin/labtender-mcp" --url http://lab.local:8080 --mode read
```

[Claude Code](https://code.claude.com/docs/en/mcp) 使用用户级配置。

```sh
claude mcp add --scope user --transport stdio labtender -- "$HOME/.local/share/labtender-mcp/bin/labtender-mcp" --url http://lab.local:8080 --mode read
```

直连从启动参数读取权限。需要修改时，先用 `codex mcp remove labtender` 或 `claude mcp remove --scope user labtender` 移除对应的直连配置，再用新命令注册。只想停用插件时，在插件页禁用或卸载即可。

## 验证与使用

重启客户端并打开新会话，发送「用 Labtender 列出设备和在线状态，只查询，不发送任务。」核对设备名、`demo`、`mode`、`management` 和 `confirmationForm`。看板管理权限和客户端权限同时生效。仅希望查询时保持 `read`。

| 权限 | 增加的工具 | 用途 |
| --- | --- | --- |
| `read`，默认 | `list_devices`、`get_device_status`、`get_materials`、`get_job_status`、`get_print_history`、`get_snapshot` | 查询设备、槽位、任务和历史。仅按用户要求取一张现场图 |
| `queue` | `prepare_job`、`discard_job`、`enqueue_job` | 预检照片或 3D 切片、释放预检、将 3D 任务加入队尾。排队不会自动开印 |
| `print` | `start_job` | 通过客户端确认表单后，在原看板管理权限内发起一次打印 |

1. 先按 `list_devices` 返回的 ID 选择设备。`prepare_job` 的来源三选一，传绝对文件路径 `file_path`、已归档的 3D 历史记录 `record`，或当前队首的 `entry`。预检本地文件会将文件传至看板。独立安装时，未指定 `--root` 不允许上传。每个 `--root` 只开放一个专用文件夹，可重复指定。单个普通文件上限 24 MiB，拒绝符号链接。
2. 3D 使用已切片的 3MF，多盘时指定 `plate`。先展示预览，核对机型、打印盘、板型、喷嘴和材料。按 `filaments` 返回的顺序核对 `choices[].id`，原色缺失时请用户确认同材质替代槽位。照片支持 JPEG、PNG 或 WebP。`fit=contain` 完整留白，`fit=cover` 居中裁切。核对实际相纸和预览，每次一张。
3. `plan_id` 仅在本次连接内有效，有效期最多 175 秒。只预检或取消时调用 `discard_job`。排队时调用一次 `enqueue_job` 并核对位置。队首准备开印时重新预检。
4. 只有明确获准且 `canStart` 为真时才调用 `start_job`。3D 按上述顺序提供 `slots`，照片省略。确认表单由客户端展示，3D 还需现场确认清板。未勾选、客户端不支持、超时、拒绝或校验失败时不会发送。禁止代替用户确认或改走直连。
5. `accepted` 表示已接收，`started` 表示已启动。继续通过 `get_job_status` 和任务历史核对实际进度。回执不明或连接中断时只读核查，避免重复提交。实物质量需另行验收。

插件提供通用操作说明。已安装的 `bambu-print-trials` 负责 Bambu 试打时的切片、材料、首层和实物核对。安装包不包含私有材料记录、设备地址或访问码。现场图、任务名和预览会进入当前智能体会话，使用前请核对客户端的数据处理设置。

## 本地验证

在仓库根目录执行 `python3 labtender-mcp/package.py` 生成 `dist/assets/labtender-mcp.zip`。在装有看板依赖的独立测试环境中运行以下命令。测试使用本机模拟设备和临时数据库，不连接真实打印机。

```sh
python -m pip install -c requirements.txt dist/assets/labtender-mcp.zip "mcp>=1.26,<2"
python -m unittest discover -s labtender-mcp/tests
```
