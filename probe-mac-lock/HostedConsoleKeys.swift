import CoreGraphics
import AppKit
import Foundation

let environment = ProcessInfo.processInfo.environment
guard environment["GITHUB_ACTIONS"] == "true", environment["RD_QA_DISPOSABLE"] == "github-hosted",
      environment["RUNNER_OS"] == "macOS", let action = CommandLine.arguments.dropFirst().first,
      CGPreflightPostEventAccess(), let source = CGEventSource(stateID: .hidSystemState) else {
    fputs("No authorized disposable hosted console keyboard.\n", stderr)
    exit(1)
}

func key(_ code: CGKeyCode, flags: CGEventFlags = []) {
    for down in [true, false] {
        if let event = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: down) {
            event.flags = flags
            event.post(tap: .cghidEventTap)
        }
    }
    Thread.sleep(forTimeInterval: 0.045)
}

func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    AXUIElementCopyAttributeValue(element, name as CFString, &value)
    return value
}

func findControl(in bundleID: String, named names: [String], pressable: Bool = false) -> AXUIElement? {
    var elements = NSRunningApplication.runningApplications(withBundleIdentifier: bundleID).map { app in
        let root = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(root, 0.3)
        return root
    }
    var visited = Set<AXUIElement>()
    for _ in 0..<700 {
        guard let element = elements.popLast() else { return nil }
        guard visited.insert(element).inserted else { continue }
        let labels = [kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute, kAXHelpAttribute]
            .compactMap { attribute(element, $0) as? String }
        if labels.contains(where: { names.contains($0) }) {
            var actions: CFArray?
            AXUIElementCopyActionNames(element, &actions)
            if !pressable || (actions as? [String])?.contains(kAXPressAction) == true { return element }
        }
        for childAttribute in [kAXChildrenAttribute, kAXWindowsAttribute, "AXExtrasMenuBar", kAXMenuBarAttribute] {
            if let value = attribute(element, childAttribute) {
                if CFGetTypeID(value) == AXUIElementGetTypeID() { elements.append(value as! AXUIElement) }
                else { elements.append(contentsOf: value as? [AXUIElement] ?? []) }
            }
        }
    }
    return nil
}

func press(_ element: AXUIElement) -> Bool {
    AXUIElementPerformAction(element, kAXPressAction as CFString) == .success
}

func clickLabeledElement(_ element: AXUIElement) -> Bool {
    guard attribute(element, "AXHidden") as? Bool != true,
          let location = attribute(element, kAXPositionAttribute),
          let size = attribute(element, kAXSizeAttribute),
          CFGetTypeID(location) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID() else { return false }
    var point = CGPoint.zero
    var extent = CGSize.zero
    guard AXValueGetValue(location as! AXValue, .cgPoint, &point),
          AXValueGetValue(size as! AXValue, .cgSize, &extent), extent.width > 0, extent.height > 0 else { return false }
    point.x += extent.width / 2
    point.y += extent.height / 2
    guard CGDisplayBounds(CGMainDisplayID()).contains(point) else { return false }
    for eventType in [CGEventType.leftMouseDown, .leftMouseUp] {
        CGEvent(mouseEventSource: source, mouseType: eventType, mouseCursorPosition: point,
                mouseButton: .left)?.post(tap: .cghidEventTap)
    }
    return true
}

let accountLabels = ["Remote Desktop Cursor QA", "rdcursorqa"]
let controlCenter = "com.apple.controlcenter"
let systemSettings = "com.apple.systempreferences"

func pressVisible(_ bundle: String, _ names: [String], attempts: Int = 5) -> Bool {
    for _ in 0..<attempts {
        if let element = findControl(in: bundle, named: names, pressable: true), press(element) { return true }
        if bundle == systemSettings, let label = findControl(in: bundle, named: names), clickLabeledElement(label) {
            return true
        }
        Thread.sleep(forTimeInterval: 0.35)
    }
    return false
}

func chooseAccountFromControlCenter() -> Bool {
    if pressVisible(controlCenter, accountLabels, attempts: 2) { return true }
    let switching = ["Fast User Switching", "User Switching"]
    if !pressVisible(controlCenter, switching, attempts: 2) {
        guard pressVisible(controlCenter, ["Control Center", "Control Centre"], attempts: 2),
              pressVisible(controlCenter, switching, attempts: 3) else { return false }
    }
    return pressVisible(controlCenter, accountLabels)
}

func openUserSwitcher() -> Int32 {
    if chooseAccountFromControlCenter() { return 0 }
    guard let settingsURL = NSWorkspace.shared.urlForApplication(withBundleIdentifier: systemSettings),
          NSWorkspace.shared.open(settingsURL) else { return 2 }
    guard pressVisible(systemSettings, ["Menu Bar"], attempts: 9) else { return 3 }
    guard pressVisible(systemSettings, ["Add Controls"]) else { return 4 }
    guard pressVisible(systemSettings, ["Fast User Switching"]) else { return 5 }
    guard pressVisible(systemSettings, ["Add to Control Center", "Add to Menu Bar"]) else { return 6 }
    _ = pressVisible(systemSettings, ["Done"], attempts: 4)
    return chooseAccountFromControlCenter() ? 0 : 7
}

func confirmTestAccountPasswordPrompt() -> Bool {
    for _ in 0..<8 {
        if findControl(in: "com.apple.loginwindow", named: accountLabels) != nil,
           let value = attribute(AXUIElementCreateSystemWide(), kAXFocusedUIElementAttribute),
           CFGetTypeID(value) == AXUIElementGetTypeID(),
           attribute(value as! AXUIElement, kAXSubroleAttribute) as? String == kAXSecureTextFieldSubrole {
            return true
        }
        Thread.sleep(forTimeInterval: 0.4)
    }
    return false
}

switch action {
case "preflight":
    break
case "lock":
    key(12, flags: [.maskControl, .maskCommand])
case "wake":
    key(49)
case "open-menu-bar":
    guard let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: systemSettings),
          NSWorkspace.shared.open(url) else { exit(2) }
    Thread.sleep(forTimeInterval: 1.1)
    guard pressVisible(systemSettings, ["Menu Bar"], attempts: 9) else { exit(3) }
case "open-control-center":
    guard pressVisible(controlCenter, ["Control Center", "Control Centre"], attempts: 4) else { exit(1) }
case "switch-to-test-account":
    guard let current = environment["RD_QA_INITIAL_CONSOLE"], current.hasPrefix("runner") else { exit(1) }
    exit(openUserSwitcher())
case "confirm-test-account-prompt":
    guard confirmTestAccountPasswordPrompt() else { exit(1) }
case "unlock":
    let keys: [Character: CGKeyCode] = ["a":0,"s":1,"d":2,"f":3,"h":4,"g":5,"z":6,"x":7,
        "c":8,"v":9,"b":11,"q":12,"w":13,"e":14,"r":15,"y":16,"t":17,"1":18,"2":19,"3":20,
        "4":21,"6":22,"5":23,"9":25,"7":26,"8":28,"0":29,"o":31,"u":32,"i":34,"p":35,
        "l":37,"j":38,"k":40,"n":45,"m":46]
    guard let path = environment["RD_QA_HOSTED_LOGIN_FILE"],
          let credential = try? String(contentsOfFile:path,encoding:.utf8), credential.count >= 16,
          credential.allSatisfy({ keys[$0] != nil }) else {
        fputs("Disposable login input is not available.\n",stderr)
        exit(1)
    }
    key(51)
    for character in credential {
        key(keys[character]!)
    }
    key(36)
default:
    exit(1)
}
