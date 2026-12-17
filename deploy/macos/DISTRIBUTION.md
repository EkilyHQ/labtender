# Labtender 的 Mac 正式版

## 安装和升级

Apple Silicon 电脑使用 `Labtender-<版本>-macos-arm64.zip`。支持 macOS 13 及以上。正式 ZIP 里只有一个 `Labtender.app`，同一份 ZIP 用于首次安装和后续的程序更新。发布页还没有这个附件时，不能通过发布页安装这一版。

1. 核对包来自已确认的发布方。下载页提供 SHA-256 时可用 `shasum -a 256` 比对。公证后重新压缩会改变 SHA-256，应当核对最终 ZIP。
2. 首次安装或从本地临时签名测试版升级，请在主机空闲时退出旧应用。解压后将应用放到当前用户有写权限的位置，建议放在个人目录的 `~/Applications`。从这里打开，避免直接从压缩包、只读卷或临时目录运行。
3. 菜单栏中选择「打开看板」。在「选项 → 网络拓扑 → 本机 → 程序更新」可以检查、预约或取消更新。「空闲时自动更新」默认关闭，主机运行期间每天检查。配对、登录启动和插件用法见[菜单栏主机](README.md)。
4. 升级只替换应用，保留 `~/Library/Application Support/Labtender`。不要删除或转发该目录，里面有节点身份和私有配置。菜单栏进程在下次启动时加载新版本。旧版应用在同目录的 `.Labtender.app.backup`，仅用于程序恢复，不能代替[数据备份](../RECOVERY.md)。

更新服务从官方 GitHub Releases 的最新稳定版读取标签、架构、文件名、地址、长度和 SHA-256，安装前重新查询。可选加速源仅转发公开附件，校验失败时回退官方直连。若版本不符、文件损坏、签名团队不对或系统不接受公证，保留原应用。请勿通过关闭 Gatekeeper、移除隔离属性或修改版本文件来处理安装问题。

主机持续空闲至少 30 秒才可领取更新。设备工作或暂停、状态未知、文件传输、计算、备份以及待确认的开印操作均可让安装延后。新包通过身份检查和预检后，切换前会再次核对当前任务状态。切换后检查服务版本、看板页面和更新功能。启动检查失败时换回旧应用并启动，保留失败提示，同一版本不会反复自动安装。

## 正式构建

使用[本机构建环境](README.md#构建与验证)，先完成前端构建和测试。签名需要本地钥匙串中有效的 Ekily LLC Developer ID Application 身份及配对私钥。私钥留在钥匙串。不要提交证书、密钥、凭据、公证日志、用户数据或本地测试包。

在 Apple 开发者账户中核对团队号。准备好同一 Apple 账户的 [App 专用密码](https://support.apple.com/zh-cn/102654)。在交互式终端设置一次，等 Apple 工具提示时再输密码。命令中的邮箱占位符换成该账号的登录邮箱。已有有效配置时直接跳过第一条命令。

```sh
xcrun notarytool store-credentials Labtender --team-id 68U6592CW5 --apple-id '你的 Apple 账户邮箱'
xcrun notarytool history --keychain-profile Labtender
```

只有得到签名和提交 Apple 公证的授权后才能执行以下步骤。每个新构建使用独立目录，确保签名后的原件与公证票据分开。命令在仓库根目录执行。

```sh
version="$(node -p 'require("./package.json").version')"
name="Labtender-$version-macos-arm64.zip"
mkdir -p "$PWD/artifacts"
job="$(mktemp -d "$PWD/artifacts/macos-sign-$version.XXXXXX")"
out="$PWD/artifacts/macos/$version"
.venv/bin/python -B deploy/macos/build.py \
  --sign 'Developer ID Application: Ekily LLC (68U6592CW5)' --output "$job"
.venv/bin/python -B deploy/macos/notarize.py "$job/$name" \
  --profile Labtender --output "$out" --submit
```

签名工具核对原生代码的开发者身份、加固运行时和安全时间戳。公证工具核对提交编号、原 ZIP 的 SHA-256 和 Apple 的通过回执。它给应用附加票据，再从最终 ZIP 重新解包，复核签名、公证、Gatekeeper 和启动预检。在可用的系统上同时执行 `syspolicy_check distribution`。验证通过后写入单包摘要及 `SHA256SUMS`，保留同目录里其他平台的摘要。

- Apple 仍在处理或网络中断时，保留提交目录和其中的 `.notary.json`。已有回执就重跑同一条公证命令，它会继续查询原提交。如果上传后尚未写入回执，先查看 Apple 的历史，找到准确的提交编号后使用 `--resume <编号>` 替代 `--submit`。不要重复上传或重签同一个包。
- 若 Apple 拒绝公证，先检查同目录的 `.notary-log.json`，修复后用新目录进行下一次构建。401 时核对双方使用同一 Apple 账号、团队和有效的 App 专用密码。参考 [Apple 公证工作流](https://developer.apple.com/documentation/security/customizing-the-notarization-workflow)。
- 输出目录已有同名但内容不同的成品时会停止。每个版本的正式附件只保留一次通过验证的构建。已发布的附件不得覆盖。

## 本地验收

```sh
(cd "$out" && shasum -a 256 -c "$name.sha256")
LABTENDER_TEST_MAC_APP="$out/$name" \
  .venv/bin/python -B -m unittest discover -s tests -p 'test_macos.py'
.venv/bin/python -B -m unittest discover -s tests -p 'test_macos_distribution.py'
.venv/bin/python -B -m unittest discover -s tests -p 'test_software.py'
swift test --package-path deploy/macos
```

在有上一版本的受控本地测试包时，可以执行升级演练。将下方的旧包路径替换为可信的本地路径。演练使用临时用户目录和本机回环地址，模拟发布元数据、更新通信和故障。第一版允许用明确指定的旧临时签名包充当升级前的测试环境。新包必须通过真实的 Apple 身份、公证和 Gatekeeper 检查。正式应用不为临时签名包开启自动更新。

```sh
LABTENDER_TEST_PREVIOUS_MAC_APP="/path/to/older/Labtender.zip" \
LABTENDER_TEST_NOTARIZED_MAC_APP="$out/$name" \
  .venv/bin/python -B -m unittest discover -s tests -p 'test_macos_upgrade.py' -v
```

签名、公证、验收都不会创建 GitHub Release。获得发布授权后，把最终 ZIP 和它的 SHA-256 纳入同版本的发布清单，并核对 GitHub 返回的正式附件摘要。不要把送审目录中的 ZIP 当作正式附件。
