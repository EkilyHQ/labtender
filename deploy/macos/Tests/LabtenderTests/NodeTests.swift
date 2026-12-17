import XCTest
@testable import Labtender

final class NodeTests: XCTestCase {
    func testURLsAndHostCommand() {
        XCTAssertEqual(Node.dashboard.host, "127.0.0.1")
        XCTAssertEqual(Node.options.fragment, "settings")
        let cmd = Node.command(URL(fileURLWithPath: "/Applications/New App.app/Contents/Resources"))
        XCTAssertEqual(cmd.0.lastPathComponent, "python3.13")
        XCTAssertEqual(cmd.1, ["-I", "-B", "/Applications/New App.app/Contents/Resources/host/mac_node.py", "supervise"])
    }

    func testNoUntrustedTextInMenu() {
        XCTAssertEqual(Node.status("ready 1.2.3"), "运行中 · v1.2.3")
        XCTAssertNotNil(Node.status("installing"))
        XCTAssertNil(Node.status("ready 1.2.3 https://example.com"))
    }
}
