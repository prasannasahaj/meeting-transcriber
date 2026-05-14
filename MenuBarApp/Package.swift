// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "MenuBarApp",
    platforms: [.macOS(.v13)],
    products: [
        .executable(name: "MeetingTranscriber", targets: ["MenuBarApp"])
    ],
    targets: [
        .executableTarget(
            name: "MenuBarApp",
            path: "Sources/MenuBarApp"
        )
    ]
)
