# 工作室副本与离线恢复

两台直接配对的 Labtender 0.23.0 或更新的兼容主机，会自动互存各自的持久数据。Pi 和 Windows 都能做接收端。双方开机并连上 Tailscale 即可，浏览器可以关闭。升级前请核对已有配对和对端的管理权限。只希望单机使用时，请在升级前解除配对。

## 看懂同步状态

在「选项 → 网络拓扑」点开主机。查看本机时，箭头指向各个保存本机数据的对端。查看另一台主机时，箭头指向本机。两端进度独立。文件数是当前源主机的去重 3MF 数，总量还包括记录、模板和已选择的加密数据。本机副本占用包含保留版本和未完成分块。旧版本缺少信息时会显示提示，设备清单为空只能说明上一次报告没有共享设备。

- 大约每 3 分钟核对一次清单。断线重连时会重试，临时错误约 45 秒后再试。按 SHA-256 去重，只传缺少的对象，单块最多 1 MiB。进度计入已校验的重复内容。文件传完之后还要校验才会显示「可恢复」。空间不足时保留原有恢复点。加密数据需另持正确的密钥才可还原。
- 复制切片原件、打印历史、文件夹与归属、持久队列及其上传件、耗材记录、官方和自建模板、已安装的订阅内容、固定的旧模板和已发布的模板库。临时上传、浏览器缓存、路径预览、日志、会话、配对私钥和更新凭据不会复制。只从原主机取数据，不再传给第三台主机。
- 3MF 本身可能带有作者、模型名称或其他工程信息。默认副本为普通文件，仅放在受信任主机的受保护目录中。默认不备份设备连接配置、访问码或清床照片。断开或解除配对会停止传输，已写入的副本仍保留。删除源文件不会立即清掉旧恢复点。请在决定共享前考虑对端的保管和删除安排。
- 每个来源保留最近 3 个不同版本，并保留最近 7 天每天的一个版本。以接收端文件时间和 UTC 日界计算。如果 3MF 从原主机消失，另将删除前的版本从发现删除时起保留至少 7 天，避免频繁上报挤掉最后一份原件。相同内容复用原有版本。只有新版本完整可用后才轮换旧版本。更长期的留存可将整个副本目录另存到受保护的离线介质，并复核所需版本。
- 每台主机的持久副本默认共用 2048 MiB，磁盘另留 512 MiB。可在接收端的 `config.json` 顶层设置整数 `replica_limit_mib`，范围为 1 到 1048576，待设备空闲时重启看板生效。降低上限不会主动清空旧副本。用量过高时请先增加容量或释放其他空间。「文件 → 本机缓存」只调整可淘汰的预览和按需缓存，不能清空恢复副本。
- 在「文件」里可以继续使用最新可用副本中的切片。恢复历史、队列记录或早期版本时使用下方离线工具。在工作室至少试做一次恢复，保存可用密钥，定期确认恢复点的日期。

## 在接收端列出和核验版本

命令在存有副本的主机上运行。不必启动来源主机。先按平台设置路径。Pi 示例使用安装服务的账号，版本号按实际安装调整。

```sh
cd "$HOME/.local/share/labtender/releases/0.23.0"
DATA="$HOME/.config/labtender"
STORE="$HOME/.local/share/labtender/replicas"
venv/bin/python -B replica_recover.py list --store "$STORE"
```

Windows 使用管理员 PowerShell 与随安装包提供的 Python。

```powershell
Set-Location "$env:ProgramFiles\Labtender\app"
$DATA = "$env:ProgramFiles\Labtender\data"
$STORE = "$DATA\replicas"
.\python.exe -I -B -X utf8 replica_recover.py list --store "$STORE"
```

按来源节点 ID、时间、文件数选择一行。第一列完整的 `.json` 文件名才是版本标识。保留原目录结构，跨平台搬运时同时复制 `versions` 和 `objects`。以下命令只向全新的目录写入。请按现场情况改好版本名和目标路径，确保有足够空间容纳临时数据库和恢复数据。普通核验会逐个复算 SHA-256。无密钥也能核验密文的完整性。

```sh
POINT='替换为清单文件名.json'
venv/bin/python -B replica_recover.py verify --store "$STORE" --snapshot "$POINT"
venv/bin/python -B replica_recover.py restore --store "$STORE" --snapshot "$POINT" --output "$HOME/labtender-recovered"
```

```powershell
$POINT = '替换为清单文件名.json'
.\python.exe -I -B -X utf8 replica_recover.py verify --store "$STORE" --snapshot "$POINT"
.\python.exe -I -B -X utf8 replica_recover.py restore --store "$STORE" --snapshot "$POINT" --output "$env:USERPROFILE\labtender-recovered"
```

## 可选的加密配置与清床照片

**事先在原主机**设置。使用独立安全介质，恢复密钥文件必须是新文件。以下示例只备份加密配置。请勿把密钥发给对端、装入副本目录或仅留在同一张 TF 卡上。限制密钥和恢复目录的读写权限，Windows 建议使用受保护的本地目录或加密移动盘。

```sh
venv/bin/python -B replica_recover.py protect --data "$DATA" --key-out /media/offline/labtender.key
```

```powershell
.\python.exe -I -B -X utf8 replica_recover.py protect --data "$DATA" --key-out 'E:\labtender.key'
```

只有明确需要异地保存清床照片时，才在 `protect` 命令后追加 `--photos 设备ID`，多个 ID 用空格分隔。对应设备还须已开启「保存清床照片」。关闭或重新开启本地留存后，原照片许可失效。重新执行 `protect` 时写入另一份新的密钥文件，沿用当前密钥并替换照片选择。执行 `unprotect --data "$DATA"` 可停止后续加密配置和照片备份。旧密文仍按版本策略保留。查看「数据同步」并等待下一个完整恢复点。

以上保护使用 AES-SIV，以来源节点和数据用途区分加密内容。请同时保护源主机本地的 `recovery-key.json`。需要解密时在 `restore` 命令末尾加 `--key` 和密钥文件路径。密钥错误会终止恢复，不发布半成品。没有密钥仍可不加 `--key` 恢复普通数据。

## 更换损坏的主机

1. 先核对现场设备实际任务，确认原主机已停止，防止两个看板同时控制同一台设备。核对所需恢复点，损坏时换用前一个已核验版本。
2. 在替换主机完成全新安装。保留新生成的身份和网络配置，备份新主机数据并在空闲时停止看板服务。仅向空白安装迁入已核实的 `print-history.sqlite3` 与 `materials.json`，保持服务账号和访问权限不变。已有数据需要另行合并，不能直接覆盖或混入其他数据库的 WAL 文件。
3. `templates.json` 保留各来源的定义，`templates/` 中每个自建模板 JSON 可从「添加设备 → 管理模板」逐个导入。重新核对订阅地址、设备和版本绑定。若有 `private-review/`，其中的旧配置、身份和照片只供授权人员离线核对。跨系统核对网络、设备 ID 和权限，按新主机实际情况重建设备。不要整目录覆盖新主机或克隆身份。清床照片仅在设备身份和留存授权均对应时恢复到该设备。重新配对工作室并验证双方上报。
4. 历史中的未结束任务会标记为未知。可执行队列保持空白。原队列、上传件和未结束任务见 `queue-review/records.json` 和同目录的 3MF。先核对实机与历史，确认尚未打印的项目再逐项重新加入队列。仍需本人核对清床和耗材，恢复工具不会接管打印。
