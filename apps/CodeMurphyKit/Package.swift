// swift-tools-version: 6.0
import PackageDescription

// Everything the apps do that is not a screen. It has no UI dependency, so its tests also run on Linux.
let package = Package(
    name: "CodeMurphyKit",
    defaultLocalization: "pt-BR",
    platforms: [.iOS(.v18), .macOS(.v15)],
    products: [.library(name: "CodeMurphyKit", targets: ["CodeMurphyKit"])],
    targets: [
        .target(name: "CodeMurphyKit", resources: [.copy("Demo")]),
        .testTarget(name: "CodeMurphyKitTests", dependencies: ["CodeMurphyKit"]),
    ]
)
