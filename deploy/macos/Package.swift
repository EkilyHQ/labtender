// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "Labtender",
    platforms: [.macOS(.v13)],
    targets: [
        .executableTarget(name: "Labtender"),
        .testTarget(name: "LabtenderTests", dependencies: ["Labtender"]),
    ]
)
