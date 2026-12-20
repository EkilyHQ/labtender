---
name: setup
description: Connect the Labtender plugin to a local dashboard after installation, or change its address or permissions when the user requests it.
---

# 设置 Labtender

本技能连接已有看板。用户明确要求在树莓派或 Linux 上安装、升级或回滚主机时，使用同插件的 `deploy`。连接失败本身不代表用户要求部署。

1. 调用此插件的 `configure_labtender`，参数为 `{}`。请用户在客户端表单中填写本机回环看板地址，选择「只读」「可排队」或「可开印」。地址、权限只通过表单收集。不要推测地址、扫描网络、编辑配置文件、执行安装命令或代替用户授权。
2. 返回 `connected` 时，用结果说明权限、设备数和模拟状态。可排队或可开印时说明本机上传目录是 `~/Labtender`，每次开印仍需独立确认。测试连接只读，到此结束。
3. 用户取消则停止。连接失败时说明原因，保留原配置。看板缺少 `/mcp` 时提示先升级看板，禁止回退到直连设备。工具不可用时请用户检查插件是否启用并在新会话中重试。客户端不支持表单时引导用户查看看板「设置 → 智能体」中的独立安装方式。不要自动重试。
