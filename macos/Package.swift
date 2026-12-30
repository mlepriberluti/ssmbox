// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "SsmboxApp",
    platforms: [
        .macOS(.v13),
    ],
    products: [
        .executable(name: "Ssmbox", targets: ["SsmboxApp"]),
    ],
    targets: [
        .executableTarget(
            name: "SsmboxApp",
            path: "Sources/SsmboxApp",
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("SwiftUI"),
                .linkedFramework("Combine"),
                .linkedFramework("Network"),
            ]
        ),
    ]
)
