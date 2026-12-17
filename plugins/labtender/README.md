# Labtender

在 Codex 桌面端中管理同一局域网内的 Labtender 看板。MCP 服务运行在看板上。插件包含 Skill、连接配置和本机文件上传工具，负责转交看板工具和确认表单。

## 首次部署

有看板时直接按下节连接。只有树莓派或 Linux 主机时，安装插件后可说「请用 Labtender 在我的树莓派上部署看板」，提供目标主机和普通账户。也可明确要求检查、升级指定版本或回滚。需要能执行命令的客户端和已授权的主机访问。部署使用 GitHub 正式发布包，校验摘要后安装，局域网管理默认关闭。参见 [deploy Skill](skills/deploy/SKILL.md) 和[主机说明](https://github.com/EkilyHQ/labtender/blob/main/deploy/README.md)。

## 连接看板

1. 打开 Codex 的插件管理，在插件来源中添加 GitHub 仓库 `EkilyHQ/labtender`。
2. 在 **Ekily Lab** 中安装 **Labtender**。安装后点「设置」（Set up），或在会话中说「请用 Labtender 配置看板连接」。
3. 在 Codex 的表单中填写看板地址，例如 `http://lab.local:8080`，选择权限并提交。看到设备数后即可查询。也可以只填 `lab.local`，默认使用 HTTP 端口 8080。

安装使用 GitHub 作为插件来源。插件优先连接经指定看板验证的已配对本机，无法验证时使用指定看板。只在受信任的网络中使用。不要填写打印机地址、密码、访问码或令牌。

| 权限 | 可执行操作 |
| --- | --- |
| 只读（默认） | 查询设备、耗材、历史和队列。按要求获取现场画面。 |
| 可排队 | 可预检、入队、删除、排序、原位替换和转移排队任务。排队不会启动机器。 |
| 可开印 | 增加 3D 和照片打印。每盘或每张均须在客户端另行确认。 |

设置仅测试读取设备和权限，不会发送任务。可排队、可开印会建立本机专用的 `~/Labtender` 文件夹。只把希望通过插件上传的文件放进去。支持已切片的 3MF 或单张 JPEG、PNG、WebP，单文件不超过 24 MiB。预检会将文件内容和文件名上传至所选看板，电脑上的完整路径只在本地使用。请先核对预览，3D 开印前还须现场确认清板、喷嘴和槽位。

## 管理排队任务

看板 0.22.0 和插件 0.5.0 起，先用 `get_job_status` 核对设备、队列版本和条目 ID。按用户指定的操作选择 `remove_queue_item`、`reorder_queue`、`replace_queue_item` 或 `move_queue_item`。替换要先对新切片执行 `prepare_job`，转移要求两台兼容打印机由同一个看板管理。核对结果中的条目、顺序、盘号和 SHA-256。连接中断时只查询，不自动重试。排序提交完整的 `entries`，替换传入预检返回的 `plan_id`，转移另传 `target_device` 和 `target_revision`。参见[参数示例](https://github.com/EkilyHQ/labtender/blob/main/labtender-mcp/README.md#修改排队任务)。

已通过检查的 3MF 在暂存期内可以被直接配对的工作室主机看到和保存。解除配对不会删除对方已缓存的副本。

## 环境与排查

- 如果能看到 Skill，却没有设备和队列工具，请更新到 0.3.1 或更新版本，再在新会话中查询队列。0.3.1 修复了桌面版 Codex 跳过本机 MCP 启动配置的问题，无需重新填写看板地址。
- 0.3.x 及以上版本需要已提供 `/mcp` 的 Labtender 看板。先升级看板再更新插件。原有地址、权限和上传目录可以继续使用。排队和开印需要为当前网络启用看板管理权限。模拟看板仅可读。
- macOS 和 Linux 使用本地 stdio。插件优先使用 Codex 桌面端的 Python 运行环境，也支持已有的 Labtender 环境或系统 Python 3.9+。照片排版和预览均由看板处理。连接工具不会下载依赖或调用安装器。
- 更换地址或权限时说「请重新设置 Labtender」。保存前先检查连接，取消或失败会保留原设置。设置保存在用户目录的 `~/.local/share/labtender-mcp/connection.json`，更新插件时保留。移除插件不会删除这个文件或本地打印文件。
- 若客户端没有刷新工具列表，请打开新会话。客户端须支持 MCP 表单才能配置插件和确认开印。独立命令行安装可参考看板「选项 → 智能体」。
- 看板与打印机保持在本地网络。工具返回的任务名、读数和请求的预览图会交给所用 AI 客户端，注意隐私。

## 工作室路由

插件 0.6.0 使用已配置的可信看板作为回退入口。每次操作前通过 `/mcp/route` 的一次性随机挑战核验本机与该看板的直接配对。双方管理访问可用时优先使用本机 127.0.0.1:8080，继承原权限模式和上传目录。验证失败或旧版不支持时回到指定看板。验证需要指定看板在线。显式 CLI 地址和直接 HTTP 客户端固定入口。旧版主机或中继不支持新路径时，请升级相关节点，不得改用同名设备。

先用 `list_devices` 查 entryNode、sharedNodes 和设备。完整 ID 为 `@主机ID:设备ID`，保留 connections 和 alternateOf 用于识别同一实体的多个入口。队列、历史和任务属于原主机。先用完整 ID 调 `get_job_status`，按最新 revision 和条目 ID 操作。转移仅限同一归属主机。切换后预检仍绑定原会话，原会话消失就重新预检。开印始终要求本人清床确认。写回执不明时只读核对原队列和任务，转移核对双方，不自动重发。

- `list_files` 分页读取入口文件库。通过 `node` 可单查指定主机。使用 `prepare_job` 的 sha256、plate 和目标设备预检已切片原件，跨入口时加 source_node 指定原件所在节点。
- `get_compute` 查看调度主机可用的插件和任务，可传 node。仅在用户明确要求切片后，使用可排队或可开印权限调用 `slice_file`。传文件归属节点 node、32 位小写十六进制任务 id、sha256、plate、provider、model、diameter、bed、material。例如 bambu-studio、A1、0.4、textured、source，实际以工作节点预设为准。只用已启用的切片插件。按返回的 coordinator 调用 `get_compute(node=coordinator)`，就绪后以 compute_id 和 source_node=coordinator 预检。切片、排队、开印分别授权。
