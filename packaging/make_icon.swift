#!/usr/bin/env swift
// Icône par défaut : initiales de l'app (1 à 2 lettres) sur carré arrondi en dégradé.
// Usage : swift make_icon.swift <dossier_de_sortie> "<Nom de l'app>"  →  <dossier>/AppIcon.icns
import AppKit

let args = CommandLine.arguments
let outDir = URL(fileURLWithPath: args.count > 1 ? args[1] : FileManager.default.currentDirectoryPath)
let name = args.count > 2 ? args[2] : "App"
let words = name.split(whereSeparator: { !$0.isLetter && !$0.isNumber })
let initials = String((words.count > 1 ? words.prefix(2).compactMap(\.first) : Array(name.prefix(1)))).uppercased()

// Teinte dérivée du nom : chaque app a sa couleur, stable d'un build à l'autre.
let hue = CGFloat(name.unicodeScalars.reduce(0) { ($0 &* 31 &+ Int($1.value)) % 360 }) / 360

let iconset = outDir.appendingPathComponent("AppIcon.iconset")
try? FileManager.default.removeItem(at: iconset)
try FileManager.default.createDirectory(at: iconset, withIntermediateDirectories: true)

func draw(size s: CGFloat) -> NSBitmapImageRep {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(s), pixelsHigh: Int(s), bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                               bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let k = s / 1024
    let rect = NSRect(x: 100 * k, y: 100 * k, width: 824 * k, height: 824 * k)
    let body = NSBezierPath(roundedRect: rect, xRadius: 185 * k, yRadius: 185 * k)
    NSGraphicsContext.saveGraphicsState()
    let shadow = NSShadow()
    shadow.shadowColor = NSColor.black.withAlphaComponent(0.3)
    shadow.shadowOffset = NSSize(width: 0, height: -10 * k)
    shadow.shadowBlurRadius = 24 * k
    shadow.set()
    NSColor.black.setFill(); body.fill()
    NSGraphicsContext.restoreGraphicsState()
    NSGradient(starting: NSColor(calibratedHue: hue, saturation: 0.65, brightness: 1.0, alpha: 1),
               ending: NSColor(calibratedHue: (hue + 0.08).truncatingRemainder(dividingBy: 1), saturation: 0.8,
                               brightness: 0.75, alpha: 1))!.draw(in: body, angle: -60)
    let font = NSFont.systemFont(ofSize: (initials.count > 1 ? 380 : 480) * k, weight: .bold)
    let attrs: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: NSColor.white.withAlphaComponent(0.96)]
    let text = NSAttributedString(string: initials, attributes: attrs)
    let ts = text.size()
    text.draw(at: NSPoint(x: rect.midX - ts.width / 2, y: rect.midY - ts.height / 2 + font.descender / 2))
    NSGraphicsContext.restoreGraphicsState()
    return rep
}

for base in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let png = draw(size: CGFloat(base * scale)).representation(using: .png, properties: [:])!
        try png.write(to: iconset.appendingPathComponent("icon_\(base)x\(base)\(scale == 2 ? "@2x" : "").png"))
    }
}
let p = Process()
p.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
p.arguments = ["-c", "icns", iconset.path, "-o", outDir.appendingPathComponent("AppIcon.icns").path]
try p.run(); p.waitUntilExit()
try? FileManager.default.removeItem(at: iconset)
exit(p.terminationStatus)
