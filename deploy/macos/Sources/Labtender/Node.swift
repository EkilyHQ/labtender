import Foundation

enum Node {
    static let dashboard = URL(string: "http://127.0.0.1:8080/")!
    static let options = URL(string: "http://127.0.0.1:8080/#settings")!

    static func command(_ resources: URL) -> (URL, [String]) {
        (resources.appendingPathComponent("runtime/bin/python3.13"),
         ["-I", "-B", resources.appendingPathComponent("host/mac_node.py").path, "supervise"])
    }

    static func status(_ line: String) -> String? {
        if line == "installing" { return "正在更新主机…" }
        if line == "starting" { return "正在启动…" }
        if line == "failed" { return "主机启动失败，请检查端口或日志" }
        guard line.range(of: #"^ready [0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}$"#,
                         options: .regularExpression) != nil else { return nil }
        return "运行中 · v" + line.dropFirst(6)
    }
}
