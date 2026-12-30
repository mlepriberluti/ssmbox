#!/usr/bin/env swift
import Foundation
import AppKit

guard CommandLine.arguments.count == 2 else {
    fputs("Usage: generate_icon.swift <output_iconset_dir>\n", stderr)
    exit(1)
}

let iconsetURL = URL(fileURLWithPath: CommandLine.arguments[1])
try FileManager.default.createDirectory(at: iconsetURL, withIntermediateDirectories: true)

func renderIcon(pixelSize: Int) -> NSBitmapImageRep {
    let size = CGFloat(pixelSize)
    let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: pixelSize,
        pixelsHigh: pixelSize,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    )!
    rep.size = NSSize(width: size, height: size)

    NSGraphicsContext.saveGraphicsState()
    let ctx = NSGraphicsContext(bitmapImageRep: rep)!
    NSGraphicsContext.current = ctx
    let cg = ctx.cgContext

    let inset = size * 0.098
    let rect = CGRect(x: inset, y: inset, width: size - inset * 2, height: size - inset * 2)
    let radius = rect.width * 0.224
    let path = CGPath(roundedRect: rect, cornerWidth: radius, cornerHeight: radius, transform: nil)

    cg.saveGState()
    cg.setShadow(
        offset: CGSize(width: 0, height: -size * 0.018),
        blur: size * 0.04,
        color: NSColor.black.withAlphaComponent(0.32).cgColor
    )
    cg.addPath(path)
    cg.setFillColor(NSColor(calibratedRed: 0.06, green: 0.11, blue: 0.16, alpha: 1.0).cgColor)
    cg.fillPath()
    cg.restoreGState()

    cg.saveGState()
    cg.addPath(path)
    cg.clip()

    let colorSpace = CGColorSpaceCreateDeviceRGB()
    let colors = [
        NSColor(calibratedRed: 0.05, green: 0.10, blue: 0.16, alpha: 1.0).cgColor,
        NSColor(calibratedRed: 0.08, green: 0.22, blue: 0.30, alpha: 1.0).cgColor,
    ] as CFArray
    if let gradient = CGGradient(colorsSpace: colorSpace, colors: colors, locations: [0.0, 1.0]) {
        cg.drawLinearGradient(
            gradient,
            start: CGPoint(x: rect.minX, y: rect.minY),
            end: CGPoint(x: rect.maxX, y: rect.maxY),
            options: []
        )
    }

    let glowColors = [
        NSColor(calibratedRed: 0.20, green: 0.82, blue: 0.88, alpha: 0.28).cgColor,
        NSColor(calibratedRed: 0.20, green: 0.82, blue: 0.88, alpha: 0.0).cgColor,
    ] as CFArray
    if let radial = CGGradient(colorsSpace: colorSpace, colors: glowColors, locations: [0.0, 1.0]) {
        let center = CGPoint(x: rect.minX + rect.width * 0.28, y: rect.maxY - rect.height * 0.22)
        cg.drawRadialGradient(
            radial,
            startCenter: center,
            startRadius: 0,
            endCenter: center,
            endRadius: rect.width * 0.72,
            options: []
        )
    }

    cg.addPath(path)
    cg.setStrokeColor(NSColor.white.withAlphaComponent(0.18).cgColor)
    cg.setLineWidth(max(1.0, size * 0.012))
    cg.strokePath()

    let symbolSize = rect.width * 0.48
    let symConfig = NSImage.SymbolConfiguration(pointSize: symbolSize, weight: .semibold)
        .applying(.init(paletteColors: [
            NSColor(calibratedRed: 0.40, green: 0.90, blue: 0.96, alpha: 1.0)
        ]))
    if let symbol = NSImage(systemSymbolName: "terminal.fill", accessibilityDescription: nil)?
        .withSymbolConfiguration(symConfig) {
        let symW = symbol.size.width
        let symH = symbol.size.height
        let scale = min((rect.width * 0.64) / max(symW, 1), (rect.height * 0.64) / max(symH, 1))
        let drawW = symW * scale
        let drawH = symH * scale
        let drawRect = NSRect(
            x: rect.midX - drawW / 2,
            y: rect.midY - drawH / 2,
            width: drawW,
            height: drawH
        )
        cg.saveGState()
        cg.setShadow(
            offset: CGSize(width: 0, height: -size * 0.02),
            blur: size * 0.045,
            color: NSColor.black.withAlphaComponent(0.35).cgColor
        )
        symbol.draw(in: drawRect, from: .zero, operation: .sourceOver, fraction: 1.0)
        cg.restoreGState()
    }

    let badgeDiameter = rect.width * 0.20
    let badgeRect = CGRect(
        x: rect.maxX - badgeDiameter - rect.width * 0.11,
        y: rect.minY + rect.height * 0.11,
        width: badgeDiameter,
        height: badgeDiameter
    )
    cg.setFillColor(NSColor(calibratedRed: 0.18, green: 0.80, blue: 0.44, alpha: 1.0).cgColor)
    cg.fillEllipse(in: badgeRect)
    cg.setStrokeColor(NSColor(calibratedRed: 0.05, green: 0.10, blue: 0.16, alpha: 1.0).cgColor)
    cg.setLineWidth(max(1.0, size * 0.022))
    cg.strokeEllipse(in: badgeRect)

    cg.restoreGState()
    NSGraphicsContext.restoreGraphicsState()
    return rep
}

let specs: [(String, Int)] = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]

for (filename, px) in specs {
    let rep = renderIcon(pixelSize: px)
    guard let data = rep.representation(using: .png, properties: [:]) else {
        fputs("Failed to encode \(filename)\n", stderr)
        exit(1)
    }
    try data.write(to: iconsetURL.appendingPathComponent(filename))
}
