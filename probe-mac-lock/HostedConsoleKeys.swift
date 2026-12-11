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

func findLoginControl(_ names: [String], pressable: Bool = false) -> AXUIElement? {
    guard let login = NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.loginwindow").first else {
        return nil
    }
    let root = AXUIElementCreateApplication(login.processIdentifier)
    AXUIElementSetMessagingTimeout(root, 0.3)
    var elements = [root]
    for _ in 0..<500 {
        guard let element = elements.popLast() else { return nil }
        let labelAttributes = [kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute]
        let labels = labelAttributes.compactMap { attribute -> String? in
            var value: CFTypeRef?
            AXUIElementCopyAttributeValue(element, attribute as CFString, &value)
            return value as? String
        }
        if labels.contains(where: { names.contains($0) }) {
            var actions: CFArray?
            AXUIElementCopyActionNames(element, &actions)
            if !pressable || (actions as? [String])?.contains(kAXPressAction) == true { return element }
        }
        var children: CFTypeRef?
        AXUIElementCopyAttributeValue(element, kAXChildrenAttribute as CFString, &children)
        elements.append(contentsOf: children as? [AXUIElement] ?? [])
    }
    return nil
}

func press(_ element: AXUIElement) -> Bool {
    AXUIElementPerformAction(element, kAXPressAction as CFString) == .success
}

func moveTo(_ element: AXUIElement) {
    var location: CFTypeRef?
    var size: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, kAXPositionAttribute as CFString, &location) == .success,
          AXUIElementCopyAttributeValue(element, kAXSizeAttribute as CFString, &size) == .success,
          let location, let size, CFGetTypeID(location) == AXValueGetTypeID(),
          CFGetTypeID(size) == AXValueGetTypeID() else { return }
    var point = CGPoint.zero
    var extent = CGSize.zero
    guard AXValueGetValue(location as! AXValue, .cgPoint, &point),
          AXValueGetValue(size as! AXValue, .cgSize, &extent) else { return }
    point.x += extent.width / 2
    point.y += extent.height / 2
    CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: point,
            mouseButton: .left)?.post(tap: .cghidEventTap)
}

switch action {
case "preflight":
    break
case "lock":
    key(12, flags: [.maskControl, .maskCommand])
case "wake":
    key(49)
case "select-test-account":
    guard let current = environment["RD_QA_INITIAL_CONSOLE"], current.hasPrefix("runner") else { exit(1) }
    for attempt in 0..<12 {
        if let account = findLoginControl(["Remote Desktop Cursor QA", "rdcursorqa"], pressable: true), press(account) {
            exit(0)
        }
        if attempt == 0, let control = findLoginControl(["Switch User", "Switch User…"], pressable: true) {
            _ = press(control)
        }
        if let account = findLoginControl([current, "Runner"]) { moveTo(account) }
        Thread.sleep(forTimeInterval: 0.4)
    }
    fputs("The named test account was unavailable through visible Lock Screen accessibility controls.\n", stderr)
    exit(1)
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
