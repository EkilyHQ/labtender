import AppKit
import ServiceManagement

@MainActor
final class MenuController: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    private let menu = NSMenu()
    private let status = NSMenuItem(title: "正在启动…", action: nil, keyEquivalent: "")
    private let login = NSMenuItem(title: "登录时启动", action: #selector(toggleLogin), keyEquivalent: "")
    private let retry = NSMenuItem(title: "重新启动主机", action: #selector(start), keyEquivalent: "r")
    private var links: [NSMenuItem] = []
    private var process: Process?
    private var quitting = false
    private var ready = false
    private var pending = Data()
    private var pipe: Pipe?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        item.button?.image = NSImage(systemSymbolName: "network", accessibilityDescription: "Labtender")
        item.button?.toolTip = "Labtender"
        menu.delegate = self
        menu.addItem(status)
        menu.addItem(.separator())
        links = [
            menu.addItem(withTitle: "打开看板", action: #selector(openDashboard), keyEquivalent: "o"),
            menu.addItem(withTitle: "主机与插件…", action: #selector(openSettings), keyEquivalent: ","),
        ]
        menu.addItem(login)
        menu.addItem(retry)
        menu.addItem(withTitle: "显示数据与日志", action: #selector(openFolder), keyEquivalent: "")
        menu.addItem(.separator())
        menu.addItem(withTitle: "退出 Labtender", action: #selector(quit), keyEquivalent: "q")
        for entry in menu.items where entry.action != nil { entry.target = self }
        item.menu = menu
        start()
    }

    func menuWillOpen(_ menu: NSMenu) {
        let state = SMAppService.mainApp.status
        login.state = state == .enabled ? .on : .off
        login.title = state == .requiresApproval ? "允许登录时启动…" : "登录时启动"
    }

    @objc private func toggleLogin() {
        let service = SMAppService.mainApp
        do {
            switch service.status {
            case .enabled: try service.unregister()
            case .requiresApproval: SMAppService.openSystemSettingsLoginItems()
            default:
                try service.register()
                if service.status == .requiresApproval { SMAppService.openSystemSettingsLoginItems() }
            }
        } catch {
            let alert = NSAlert()
            alert.messageText = "未能变更登录启动设置"
            alert.informativeText = "请把 Labtender 放入应用程序文件夹后，在系统设置的登录项中确认。"
            alert.runModal()
        }
    }

    @objc private func openDashboard() { if ready { NSWorkspace.shared.open(Node.dashboard) } }
    @objc private func openSettings() { if ready { NSWorkspace.shared.open(Node.options) } }
    @objc private func openFolder() {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        NSWorkspace.shared.open(base.appendingPathComponent("Labtender"))
    }

    private func update(_ line: String) {
        guard let message = Node.status(line) else { return }
        status.title = message
        ready = line.hasPrefix("ready ")
        for entry in links { entry.isHidden = !ready }
        retry.isHidden = process != nil
    }

    private func read(_ data: Data) {
        pending.append(data)
        while let end = pending.firstIndex(of: 10) {
            let line = String(decoding: pending[..<end], as: UTF8.self)
            pending.removeSubrange(...end)
            update(line)
        }
        if pending.count > 512 { pending.removeAll() }
    }

    @objc private func start() {
        guard process == nil, let root = Bundle.main.resourceURL else { return }
        let proc = Process(), output = Pipe()
        process = proc
        pipe = output
        update("starting")
        (proc.executableURL, proc.arguments) = Node.command(root)
        proc.standardInput = FileHandle.nullDevice
        proc.standardOutput = output
        proc.standardError = FileHandle.nullDevice
        output.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let bytes = handle.availableData
            if bytes.isEmpty { handle.readabilityHandler = nil; return }
            DispatchQueue.main.async { self?.read(bytes) }
        }
        proc.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async { self?.stopped() }
        }
        do { try proc.run() } catch { stopped() }
    }

    private func stopped() {
        pipe?.fileHandleForReading.readabilityHandler = nil
        pipe = nil
        process = nil
        pending.removeAll()
        update("failed")
        if quitting { NSApp.reply(toApplicationShouldTerminate: true) }
    }

    @objc private func quit() { NSApp.terminate(nil) }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let proc = process, proc.isRunning else { return .terminateNow }
        quitting = true
        proc.terminate()
        return .terminateLater
    }
}

@main
struct LabtenderApp {
    @MainActor static func main() {
        let app = NSApplication.shared
        let controller = MenuController()
        app.delegate = controller
        withExtendedLifetime(controller) { app.run() }
    }
}
