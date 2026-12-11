import AppKit

let directory = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)

final class Pattern: NSView {
    let pointer: NSCursor = {
        let image = NSImage(size: NSSize(width: 28, height: 28), flipped: false) { rect in
            NSColor.magenta.setFill()
            rect.fill()
            NSColor.black.setFill()
            NSRect(x: 8, y: 8, width: 12, height: 12).fill()
            return true
        }
        return NSCursor(image: image, hotSpot: NSPoint(x: 1, y: 1))
    }()
    var shape = "custom"
    var tick = 0
    override func resetCursorRects() {
        let cursor: NSCursor
        switch shape {
        case "text": cursor = .iBeam
        case "resize": cursor = .resizeLeftRight
        case "arrow", "software": cursor = .arrow
        default: cursor = pointer
        }
        addCursorRect(bounds, cursor: cursor)
    }
    override func draw(_ dirtyRect: NSRect) {
        NSColor(calibratedRed: 0.06, green: 0.44, blue: 0.36, alpha: 1).setFill()
        bounds.fill()
        NSColor(calibratedRed: 0.15, green: 0.58, blue: 0.46, alpha: 1).setFill()
        NSRect(x: 16 + 38 * (tick % 6), y: 16, width: 30, height: 30).fill()
        if shape == "software" {
            NSColor.magenta.setFill()
            NSRect(x: bounds.midX - 8, y: bounds.midY - 8, width: 16, height: 16).fill()
        }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let display = NSScreen.main!.visibleFrame
let window = NSWindow(contentRect: NSRect(x: display.midX - 330, y: display.midY - 225, width: 660, height: 450),
                      styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
window.title = "Remote Desktop cursor test pattern"
window.collectionBehavior = [.fullScreenPrimary]
let pattern = Pattern(frame: window.contentView!.bounds)
window.contentView = pattern
window.makeKeyAndOrderFront(nil)
app.activate(ignoringOtherApps: true)
var lastCommand = ""
Timer.scheduledTimer(withTimeInterval: 0.2, repeats: true) { _ in
    let command = (try? String(contentsOf: directory.appendingPathComponent("mac-fixture-command"), encoding: .utf8)) ?? ""
    if command != lastCommand {
        lastCommand = command
        if command.hasPrefix("fullscreen") != window.styleMask.contains(.fullScreen),
           command.hasPrefix("fullscreen") || command.hasPrefix("windowed") {
            window.toggleFullScreen(nil)
        } else if command.hasPrefix("shape-") {
            pattern.shape = String(command.dropFirst(6))
            window.invalidateCursorRects(for: pattern)
        } else if command.hasPrefix("quit") { app.terminate(nil) }
    }
    if let screen = window.screen, let content = window.contentView {
        let rect = window.convertToScreen(content.convert(content.bounds, to: nil))
        let state: [String: Any] = ["fullscreen": window.styleMask.contains(.fullScreen), "shape": pattern.shape,
            "midX": rect.midX, "midY": NSScreen.screens[0].frame.maxY - rect.midY,
            "hostWidth": screen.frame.width, "hostHeight": screen.frame.height]
        if let data = try? JSONSerialization.data(withJSONObject: state) {
            try? data.write(to: directory.appendingPathComponent("mac-fixture-state.json"), options: .atomic)
        }
    }
    pattern.tick += 1
    pattern.needsDisplay = true
}
app.run()
