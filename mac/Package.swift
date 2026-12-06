// swift-tools-version: 5.9
import PackageDescription
let package = Package(name: "MacRemoteHost", platforms: [.macOS(.v14)], products: [
    .executable(name: "MacRemoteHost", targets: ["MacRemoteHost"]),
    .executable(name: "CodecProbe", targets: ["CodecProbe"])
], targets: [
    .target(name: "RemoteCore"),
    .executableTarget(name: "MacRemoteHost", dependencies: ["RemoteCore"]),
    .executableTarget(name: "CodecProbe", dependencies: ["RemoteCore"]),
    .testTarget(name: "RemoteCoreTests", dependencies: ["RemoteCore"])
])
