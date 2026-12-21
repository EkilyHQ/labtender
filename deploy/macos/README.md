# macOS 工作室主机

本目录提供 macOS 13 及以上的菜单栏客户端和随包运行的 Labtender 服务。当前为本机构建，按构建机架构出包。仅验证了 Apple Silicon。正式分发前还需完成 Developer ID 签名、Apple 公证、附加票据和最终验证。

## 使用

1. 在本机解压，将 `Labtender.app` 放在当前用户可写且位置固定的应用目录，建议 `~/Applications`。避免从压缩包、临时目录或只读磁盘直接运行。仅使用自己构建的测试包或通过发布校验的正式版。测试包不适合转发。
2. 启动应用，在菜单栏的网络图标中选「打开看板」或「主机与插件…」。看板为 <http://127.0.0.1:8080/>，管理服务使用本机 8081 端口。首次启动使用独立的空白配置。在系统提示时允许本地网络访问。
3. 若希望登录 macOS 后自动运行，从菜单勾选「登录时启动」。系统要求时在「系统设置 → 通用 → 登录项」中批准。退出应用、注销用户和睡眠都会影响计算可用性。
4. 在本机「选项 → 网络拓扑 → 本机 → 共享实验室」按[工作室成员说明](../HOST-PLUGINS.md#工作室成员)创建或加入。0.31.0 起，任一成员可邀请或移出其他主机。可信网络可开启局域网直连，校园网等公共网络可选择「仅用 Tailscale 开启」。0.27.0 起，已配对主机还可转发其他成员的设备画面与控制请求。请先核对整个工作室的管理用户范围。「Tailscale · Surge」表示本机的代理已就绪，局域网直连仍会显示青绿色。经 Surge 入站转发时仍需校验主机身份，无法直连的设备可通过其他成员中转。只做计算的 Mac 无需重复添加打印机。使用切片前需另装 Bambu Studio 及预设，默认查找 `/Applications/BambuStudio.app` 或 `/Applications/Bambu Studio.app`。清床训练和辅助判断可分别启用。如果由 Mac 直接连接 H.264 相机并抓取单帧，还需要自行安装 FFmpeg。启动器会在系统路径、`/opt/homebrew/bin` 和 `/usr/local/bin` 查找。计算节点处理已有照片不依赖 FFmpeg。
5. 若菜单提示启动失败，通过「显示数据与日志」检查 `node.log` 和端口冲突，解决后选「重新启动主机」。配置、节点身份、配对记录和模型在 `~/Library/Application Support/Labtender`。升级替换应用时保留数据目录。不要将此目录作为另一台机器的初始配置或随安装包发送。

## 更新与恢复

正式签名版支持手动立即更新，自动更新仅等待正在发送的开印任务结束。更新器按架构读取 GitHub Release 的 `Labtender-<version>-macos-<arm64|x86_64>.zip`，按官方元数据校验大小、SHA-256 和版本。再核对应用标识与现有签名团队，运行新安装包预检，立即切换前复核任务和更新许可。条件不符时保留当前应用。新服务启动失败时自动换回上一版，成功后保留一个同目录回滚包 `.Labtender.app.backup`。菜单栏程序在下次打开时载入新版。回滚包只含程序，请另外核实[数据副本](../RECOVERY.md)。

本机临时签名的测试包禁用自动安装。请勿通过修改版本记录或关闭签名检查来开启更新。正式版首次安装需手动替换测试包。

## 构建与验证

使用带 Swift 5.9 或更高版本的 Xcode、Node.js 及可重定位的 CPython 3.13。本机 Python 主程序只能依赖系统库。依赖应安装在独立虚拟环境，打包器按锁定版本和 wheel 的 RECORD 哈希复制所需文件，不打包开发环境或本机数据。在仓库根目录执行以下命令。

```sh
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -r deploy/macos/dependencies.lock
npm ci
npm run build
(cd deploy/macos && swift build && swift test)
python -B deploy/macos/build.py
LABTENDER_TEST_MAC_APP="$(find artifacts/macos -name '*.zip' | sort | tail -1)" \
  python -B -m unittest discover -s tests -p 'test_macos.py'
```

默认构建使用本地临时签名。测试覆盖应用解包、启动、身份持久化、插件和更新失败恢复。自动更新测试使用隔离的更新包和替代的团队身份，不会变更系统登录项或发起公证。切片测试见[主机插件](../HOST-PLUGINS.md)。

在获得正式签名和分发授权后，使用构建器的 `--sign` 选项指定本机 Developer ID Application 身份。私钥留在登录钥匙串。另行完成公证、附加票据、签名和 Gatekeeper 核验后，按打包器相同的仅文件结构重新生成最终 ZIP，保留文件执行位，并针对最终字节重新校验和测试。证书请求、开发者证书、私钥和公证认证材料都不进入仓库或应用包。
