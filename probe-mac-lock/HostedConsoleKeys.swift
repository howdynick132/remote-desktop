import CoreGraphics
import AppKit
import Foundation
import ImageIO
import IOKit
import Vision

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

func mouseClick(_ point: CGPoint) {
    CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: point,
            mouseButton: .left)?.post(tap: .cghidEventTap)
    Thread.sleep(forTimeInterval: 0.1)
    for eventType in [CGEventType.leftMouseDown, .leftMouseUp] {
        let event = CGEvent(mouseEventSource: source, mouseType: eventType,
                            mouseCursorPosition: point, mouseButton: .left)
        event?.setIntegerValueField(.mouseEventClickState, value: 1)
        event?.post(tap: .cghidEventTap)
        Thread.sleep(forTimeInterval: 0.07)
    }
}

func mouseDrag(from start: CGPoint, to end: CGPoint) {
    CGEvent(mouseEventSource: source, mouseType: .mouseMoved,
            mouseCursorPosition: start, mouseButton: .left)?.post(tap: .cghidEventTap)
    Thread.sleep(forTimeInterval: 0.1)
    CGEvent(mouseEventSource: source, mouseType: .leftMouseDown,
            mouseCursorPosition: start, mouseButton: .left)?.post(tap: .cghidEventTap)
    Thread.sleep(forTimeInterval: 0.15)
    for step in 1...26 {
        let distance = CGFloat(step) / 26
        let point = CGPoint(x: start.x + (end.x - start.x) * distance,
                            y: start.y + (end.y - start.y) * distance)
        CGEvent(mouseEventSource: source, mouseType: .leftMouseDragged,
                mouseCursorPosition: point, mouseButton: .left)?.post(tap: .cghidEventTap)
        Thread.sleep(forTimeInterval: 0.02)
    }
    CGEvent(mouseEventSource: source, mouseType: .leftMouseUp,
            mouseCursorPosition: end, mouseButton: .left)?.post(tap: .cghidEventTap)
}

func screenshotWords() -> [(String, CGRect)] {
    let temporaryFile = FileManager.default.temporaryDirectory
        .appendingPathComponent("rd-visual-\(UUID().uuidString).png")
    defer { try? FileManager.default.removeItem(at: temporaryFile) }
    let capture = Process()
    capture.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
    capture.arguments = ["-x", "-m", temporaryFile.path]
    capture.standardOutput = FileHandle.nullDevice
    capture.standardError = FileHandle.nullDevice
    guard (try? capture.run()) != nil else { return [] }
    let deadline = Date().addingTimeInterval(6)
    while capture.isRunning && Date() < deadline { Thread.sleep(forTimeInterval: 0.05) }
    if capture.isRunning {
        capture.terminate()
        return []
    }
    guard capture.terminationStatus == 0 else { return [] }
    return recognizedWords(in: temporaryFile)
}

func recognizedWords(in imageFile: URL) -> [(String, CGRect)] {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["en-US"]
    let image = VNImageRequestHandler(url: imageFile)
    guard (try? image.perform([request])) != nil else { return [] }
    return (request.results ?? []).compactMap { item in
        guard let text = item.topCandidates(1).first, text.confidence >= 0.7 else { return nil }
        return (text.string, item.boundingBox)
    }
}

func sequoiaReadStatusMenu(in imageFile: URL, height: CGFloat) -> [(String, CGPoint)] {
    guard let imageSource = CGImageSourceCreateWithURL(imageFile as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(imageSource, 0, nil) else { return [] }
    let display = CGDisplayBounds(CGMainDisplayID())
    guard CGFloat(image.width) == display.width, CGFloat(image.height) == display.height else { return [] }
    let start = floor(display.width * 0.68)
    let rectangle = CGRect(x: start, y: 0, width: display.width - start, height: height)
    guard let crop = image.cropping(to: rectangle) else { return [] }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["en-US"]
    guard (try? VNImageRequestHandler(cgImage: crop).perform([request])) != nil else { return [] }
    return (request.results ?? []).compactMap { item in
        guard let word = item.topCandidates(1).first, word.confidence >= 0.7 else { return nil }
        let point = CGPoint(x: display.minX + rectangle.minX + item.boundingBox.midX * rectangle.width,
                            y: display.minY + (1 - item.boundingBox.midY) * rectangle.height)
        return (word.string, point)
    }
}

func visibleLabel(_ labels: [String]) -> CGRect? {
    let labels = Set(labels.map { $0.lowercased() })
    return screenshotWords().first { labels.contains($0.0.lowercased()) }?.1
}

func screenPoint(_ box: CGRect) -> CGPoint {
    let display = CGDisplayBounds(CGMainDisplayID())
    return CGPoint(x: display.minX + box.midX * display.width,
                   y: display.minY + (1 - box.midY) * display.height)
}

func clickVisibleLabel(_ labels: [String]) -> Bool {
    guard let box = visibleLabel(labels) else { return false }
    mouseClick(screenPoint(box))
    return true
}

func directUserSwitchingRow() -> [(String, CGRect)] {
    let words = screenshotWords()
    guard words.contains(where: { $0.0 == "Menu Bar" && $0.1.minX > 0.4 && $0.1.midY > 0.70 }),
          words.contains(where: { $0.0 == "Text Input" }) else { return [] }
    return words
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
    mouseClick(point)
    return true
}

let accountLabels = ["Remote Desktop Cursor QA", "rdcursorqa"]
let controlCenter = "com.apple.controlcenter"
let systemSettings = "com.apple.systempreferences"

func stockSharingPoints() -> (CGPoint, CGPoint)? {
    guard let app = NSWorkspace.shared.frontmostApplication,
          app.bundleIdentifier == systemSettings,
          let path = environment["RD_QA_STOCK_SHARING_FRAME"] else { return nil }
    let process = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(process, 1)
    guard let windows = attribute(process, kAXWindowsAttribute) as? [AXUIElement],
          windows.count == 1, let window = windows.first,
          attribute(window, kAXRoleAttribute) as? String == kAXWindowRole else {
        print("The active Settings app did not expose one Accessibility main window.")
        return nil
    }
    let onScreen = (CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
                    as? [[String: Any]] ?? []).filter { surface in
        surface[kCGWindowOwnerPID as String] as? Int == Int(app.processIdentifier)
            && surface[kCGWindowLayer as String] as? Int == 0
    }
    guard onScreen.count == 1, let bounds = onScreen[0][kCGWindowBounds as String] as? NSDictionary,
          let frame = CGRect(dictionaryRepresentation: bounds),
          frame.width >= 300, frame.height >= 200 else {
        print("The active Settings app did not expose one matching visible WindowServer surface.")
        return nil
    }
    let words = recognizedWords(in: URL(fileURLWithPath: path))
    func point(_ label: String) -> CGPoint? {
        guard let bounds = words.first(where: { $0.0 == label })?.1 else { return nil }
        let point = screenPoint(bounds)
        return frame.contains(point) ? point : nil
    }
    guard let heading = point("Sharing"), let file = point("File Sharing"),
          let center = point("Screen Sharing"), let remote = point("Remote Management"),
          heading.y < file.y, file.y < center.y, center.y < remote.y,
          abs(file.x - center.x) < frame.width * 0.08,
          center.x > frame.minX + frame.width * 0.35, center.x < frame.minX + frame.width * 0.62
          else {
        print("The verified capture did not place the complete stock Sharing landmarks inside the Settings window.")
        return nil
    }
    return (CGPoint(x: frame.maxX - frame.width * 0.10, y: center.y),
            CGPoint(x: frame.maxX - frame.width * 0.056, y: center.y))
}

func recoverVerifiedSettingsWindow() -> Bool {
    guard let app = NSWorkspace.shared.frontmostApplication,
          app.bundleIdentifier == systemSettings else { return false }
    let visible = (CGWindowListCopyWindowInfo([.optionAll, .excludeDesktopElements], kCGNullWindowID)
                   as? [[String: Any]] ?? []).filter { window in
        window[kCGWindowOwnerPID as String] as? Int == Int(app.processIdentifier)
            && window[kCGWindowLayer as String] as? Int == 0
    }
    let onsite = visible.filter { $0[kCGWindowIsOnscreen as String] as? Bool == true }.count
    let process = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(process, 1)
    let windows = AXIsProcessTrusted() ? attribute(process, kAXWindowsAttribute) as? [AXUIElement] ?? [] : []
    print("Verified Settings process: WindowServer windows \(visible.count), on-screen \(onsite), Accessibility windows \(windows.count)")
    guard onsite == 0, windows.count == 1, let window = windows.first,
          attribute(window, kAXRoleAttribute) as? String == kAXWindowRole else { return false }
    if attribute(window, kAXMinimizedAttribute) as? Bool == true {
        return AXUIElementSetAttributeValue(window, kAXMinimizedAttribute as CFString, kCFBooleanFalse) == .success
    }
    guard let position = attribute(window, kAXPositionAttribute), let size = attribute(window, kAXSizeAttribute),
          CFGetTypeID(position) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID() else { return false }
    var origin = CGPoint.zero
    var extent = CGSize.zero
    guard AXValueGetValue(position as! AXValue, .cgPoint, &origin),
          AXValueGetValue(size as! AXValue, .cgSize, &extent),
          extent.width >= 300, extent.height >= 200 else { return false }
    let display = CGDisplayBounds(CGMainDisplayID())
    guard !CGRect(origin: origin, size: extent).intersects(display) else { return false }
    var target = CGPoint(x: display.minX + 70, y: display.minY + 70)
    guard let value = AXValueCreate(.cgPoint, &target),
          AXUIElementSetAttributeValue(window, kAXPositionAttribute as CFString, value) == .success else { return false }
    _ = AXUIElementPerformAction(window, kAXRaiseAction as CFString)
    return true
}

func verifiedStockSharingSwitch(expectedValue: NSNumber = 0) -> AXUIElement? {
    guard AXIsProcessTrusted(), let app = NSWorkspace.shared.frontmostApplication,
          app.bundleIdentifier == systemSettings else { return nil }
    let process = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(process, 0.2)
    guard let windows = attribute(process, kAXWindowsAttribute) as? [AXUIElement],
          windows.count == 1, let window = windows.first,
          attribute(window, kAXRoleAttribute) as? String == kAXWindowRole,
          attribute(window, kAXMinimizedAttribute) as? Bool != true else {
        print("The one exact visible Sharing Settings window was not available through Accessibility.")
        return nil
    }
    let onScreen = (CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
                    as? [[String: Any]] ?? []).filter { surface in
        surface[kCGWindowOwnerPID as String] as? Int == Int(app.processIdentifier)
            && surface[kCGWindowLayer as String] as? Int == 0
    }
    guard onScreen.count == 1, let bounds = onScreen[0][kCGWindowBounds as String] as? NSDictionary,
          let frame = CGRect(dictionaryRepresentation: bounds),
          frame.width >= 300, frame.height >= 200 else { return nil }
    var elements = [window]
    var seen = Set<AXUIElement>()
    var named = [AXUIElement]()
    var sharingHeading = attribute(window, kAXTitleAttribute) as? String == "Sharing"
    for _ in 0..<350 {
        guard let item = elements.popLast() else { break }
        guard seen.insert(item).inserted else { continue }
        let role = attribute(item, kAXRoleAttribute) as? String ?? ""
        if !sharingHeading, role == kAXStaticTextRole || role == "AXHeading" {
            sharingHeading = attribute(item, kAXValueAttribute) as? String == "Sharing"
                || attribute(item, kAXTitleAttribute) as? String == "Sharing"
        }
        if role == kAXCheckBoxRole || role == "AXSwitch" {
            var labels = [kAXTitleAttribute, kAXDescriptionAttribute, kAXHelpAttribute]
                .compactMap { attribute(item, $0) as? String }
            if let reference = attribute(item, kAXTitleUIElementAttribute),
               CFGetTypeID(reference) == AXUIElementGetTypeID() {
                let label = reference as! AXUIElement
                labels.append(contentsOf: [kAXTitleAttribute, kAXValueAttribute]
                    .compactMap { attribute(label, $0) as? String })
            }
            if labels.contains("Screen Sharing") { named.append(item) }
        }
        if let children = attribute(item, kAXChildrenAttribute) as? [AXUIElement] {
            elements.append(contentsOf: children)
        }
    }
    guard sharingHeading, elements.isEmpty, named.count == 1, let control = named.first,
          let position = attribute(control, kAXPositionAttribute),
          let size = attribute(control, kAXSizeAttribute),
          CFGetTypeID(position) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID() else {
        print("Visible Sharing heading \(sharingHeading), exact Screen Sharing switch candidates \(named.count)")
        return nil
    }
    var origin = CGPoint.zero
    var extent = CGSize.zero
    var actions: CFArray?
    guard AXValueGetValue(position as! AXValue, .cgPoint, &origin),
          AXValueGetValue(size as! AXValue, .cgSize, &extent),
          extent.width > 0, extent.height > 0, frame.contains(CGRect(origin: origin, size: extent)),
          attribute(control, kAXEnabledAttribute) as? Bool == true,
          attribute(control, kAXHiddenAttribute) as? Bool != true,
          attribute(control, kAXValueAttribute) as? NSNumber == expectedValue,
          AXUIElementCopyActionNames(control, &actions) == .success,
          (actions as? [String])?.contains(kAXPressAction) == true else {
        print("The named Screen Sharing switch was not confirmed in the requested state, enabled, pressable and inside the shown window.")
        return nil
    }
    return control
}

func accessibleFrame(_ element: AXUIElement) -> CGRect? {
    guard let position = attribute(element, kAXPositionAttribute), let size = attribute(element, kAXSizeAttribute),
          CFGetTypeID(position) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID() else { return nil }
    var origin = CGPoint.zero
    var extent = CGSize.zero
    guard AXValueGetValue(position as! AXValue, .cgPoint, &origin),
          AXValueGetValue(size as! AXValue, .cgSize, &extent),
          extent.width > 0, extent.height > 0 else { return nil }
    return CGRect(origin: origin, size: extent)
}

func openVerifiedStockSharingInformation() -> Bool {
    guard let control = verifiedStockSharingSwitch(expectedValue: 1),
          let toggleFrame = accessibleFrame(control) else { return false }
    var current = control
    for _ in 0..<3 {
        guard let parent = attribute(current, kAXParentAttribute),
              CFGetTypeID(parent) == AXUIElementGetTypeID() else { return false }
        current = parent as! AXUIElement
        let buttons = (attribute(current, kAXChildrenAttribute) as? [AXUIElement] ?? []).filter { candidate in
            guard attribute(candidate, kAXRoleAttribute) as? String == kAXButtonRole,
                  attribute(candidate, kAXEnabledAttribute) as? Bool == true,
                  let button = accessibleFrame(candidate),
                  abs(button.midY - toggleFrame.midY) < max(8, toggleFrame.height * 0.55),
                  button.midX > toggleFrame.maxX, button.midX < toggleFrame.maxX + 45 else { return false }
            let labels = [kAXDescriptionAttribute, kAXHelpAttribute, kAXTitleAttribute]
                .compactMap { attribute(candidate, $0) as? String }.map { $0.lowercased() }
            return labels.contains { $0 == "info" || $0.hasSuffix(" info") || $0.contains("more info")
                || $0.contains("details") || $0.contains("information") }
        }
        if buttons.count == 1, let info = buttons.first { return press(info) }
    }
    let display = CGDisplayBounds(CGMainDisplayID())
    let x = (toggleFrame.midX - display.minX) / display.width
    let y = (toggleFrame.midY - display.minY) / display.height
    guard abs(x - 1245.0 / 1920) < 0.006, abs(y - 413.0 / 1080) < 0.008 else {
        print("The on switch did not have an identifiable, enabled stock Info button in its row.")
        return false
    }
    // The verified macOS 15 Sharing pane shows this stock Info button directly right of that exact switch.
    mouseClick(CGPoint(x: display.minX + display.width * (1277.0 / 1920), y: toggleFrame.midY))
    return true
}

func describeStockSharingAccess() {
    guard AXIsProcessTrusted(), let app = NSWorkspace.shared.frontmostApplication,
          app.bundleIdentifier == systemSettings else { return }
    let process = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(process, 0.2)
    var elements = attribute(process, kAXWindowsAttribute) as? [AXUIElement] ?? []
    var selected = "not exposed"
    var protectedConsoleOption = false
    var seen = Set<AXUIElement>()
    for _ in 0..<350 {
        guard let item = elements.popLast() else { break }
        guard seen.insert(item).inserted else { continue }
        let role = attribute(item, kAXRoleAttribute) as? String
        if role == kAXPopUpButtonRole, let value = attribute(item, kAXValueAttribute) as? String,
           value == "All users" || value == "Only these users" {
            selected = value
        }
        if role == kAXCheckBoxRole || role == "AXSwitch" {
            let label = [kAXTitleAttribute, kAXDescriptionAttribute]
                .compactMap { attribute(item, $0) as? String }
            protectedConsoleOption = protectedConsoleOption
                || label.contains { $0.localizedCaseInsensitiveContains("VNC viewers may control screen with password") }
        }
        elements.append(contentsOf: attribute(item, kAXChildrenAttribute) as? [AXUIElement] ?? [])
    }
    print("Stock Sharing access menu \(selected), password-protected VNC option \(protectedConsoleOption)")
}

func protectedVNCControls(expectedValue: NSNumber) -> (AXUIElement, AXUIElement?, AXUIElement)? {
    guard AXIsProcessTrusted(), let app = NSWorkspace.shared.frontmostApplication,
          app.bundleIdentifier == systemSettings else { return nil }
    let process = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(process, 0.2)
    guard let windows = attribute(process, kAXWindowsAttribute) as? [AXUIElement],
          windows.count == 1, let window = windows.first,
          attribute(window, kAXRoleAttribute) as? String == kAXWindowRole,
          let frame = accessibleFrame(window) else { return nil }
    var elements = [window]
    var seen = Set<AXUIElement>()
    var switches = [AXUIElement](), namedSwitches = [AXUIElement]()
    var fields = [AXUIElement](), done = [AXUIElement]()
    var toggleLabel: CGRect?, passwordLabel: CGRect?
    var onHeading = false, accessPopup = false
    let vncLabel = "VNC viewers may control screen with password"
    for _ in 0..<350 {
        guard let item = elements.popLast() else { break }
        guard seen.insert(item).inserted else { continue }
        let role = attribute(item, kAXRoleAttribute) as? String ?? ""
        let labels = [kAXTitleAttribute, kAXDescriptionAttribute, kAXHelpAttribute]
            .compactMap { attribute(item, $0) as? String }
        if role == kAXStaticTextRole || role == "AXHeading" {
            let value = attribute(item, kAXValueAttribute) as? String
            onHeading = onHeading || labels.contains("Screen Sharing: On") || value == "Screen Sharing: On"
                || labels.contains("Screen Sharing") || value == "Screen Sharing"
            if labels.contains("Password") || value == "Password" { passwordLabel = accessibleFrame(item) }
            if labels.contains(vncLabel) || value == vncLabel { toggleLabel = accessibleFrame(item) }
        }
        if role == kAXPopUpButtonRole, let value = attribute(item, kAXValueAttribute) as? String,
           value == "Only these users" || value == "All users" {
            accessPopup = true
        }
        if role == kAXCheckBoxRole || role == "AXSwitch" {
            switches.append(item)
            if labels.contains(vncLabel) { namedSwitches.append(item) }
        }
        if role == kAXTextFieldRole,
           attribute(item, kAXSubroleAttribute) as? String == kAXSecureTextFieldSubrole {
            fields.append(item)
        }
        if role == kAXButtonRole, labels.contains("Done") { done.append(item) }
        elements.append(contentsOf: attribute(item, kAXChildrenAttribute) as? [AXUIElement] ?? [])
    }
    let rowCandidates = namedSwitches.isEmpty ? switches.filter { item in
        guard let label = toggleLabel, let box = accessibleFrame(item) else { return false }
        return abs(box.midY - label.midY) <= 8 && box.minX > label.maxX
    } : namedSwitches
    var toggles = [AXUIElement]()
    if done.count == 1, let finish = done.first, let finishFrame = accessibleFrame(finish) {
        for item in rowCandidates {
            var actions: CFArray?
            guard let box = accessibleFrame(item), frame.contains(box),
                  box.midX >= finishFrame.minX - 4, box.maxX <= finishFrame.maxX + 4,
                  attribute(item, kAXValueAttribute) as? NSNumber == expectedValue,
                  attribute(item, kAXEnabledAttribute) as? Bool == true,
                  AXUIElementCopyActionNames(item, &actions) == .success,
                  (actions as? [String])?.contains(kAXPressAction) == true else { continue }
            if !toggles.contains(where: { other in
                CFEqual(item, other)
                    || (accessibleFrame(other) == box
                        && attribute(other, kAXRoleAttribute) as? String == attribute(item, kAXRoleAttribute) as? String)
            }) {
                toggles.append(item)
            }
        }
    }
    let secureFields = fields.filter { item in
        guard let label = passwordLabel, let box = accessibleFrame(item) else { return false }
        return abs(box.midY - label.midY) <= 8 && box.minX > label.maxX && frame.contains(box)
    }
    guard elements.isEmpty, onHeading, accessPopup,
          toggles.count == 1, let toggle = toggles.first,
          done.count == 1, let finish = done.first,
          [toggle, finish].allSatisfy({ element in
              accessibleFrame(element).map { frame.contains($0) } ?? false
          }),
          attribute(toggle, kAXValueAttribute) as? NSNumber == expectedValue,
          attribute(toggle, kAXEnabledAttribute) as? Bool == true else {
        print("Stock Options check heading \(onHeading), access popup \(accessPopup), same-row switches \(rowCandidates.count), verified modal switches \(toggles.count), secure field candidates \(secureFields.count), Done candidates \(done.count)")
        return nil
    }
    return (toggle, secureFields.count == 1 ? secureFields.first : nil, finish)
}

func setPrivateStockVNCPassword() -> Bool {
    guard let file = environment["RD_QA_STOCK_VNC_PASSWORD_FILE"],
          let password = try? String(contentsOfFile: file, encoding: .utf8), password.count == 8,
          password.allSatisfy({ $0 != " " && keys[$0] != nil }),
          let (_, verifiedField, _) = protectedVNCControls(expectedValue: 1), let field = verifiedField,
          let app = NSWorkspace.shared.frontmostApplication, app.bundleIdentifier == systemSettings else {
        print("The enabled stock Options modal did not expose its unique secure Password field.")
        return false
    }
    guard attribute(field, kAXEnabledAttribute) as? Bool == true else {
        print("The verified secure stock Password field was still disabled after enabling VNC.")
        return false
    }
    let process = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(process, 0.2)
    var settable = DarwinBoolean(false)
    var requestedByAX = false
    if AXUIElementIsAttributeSettable(field, kAXFocusedAttribute as CFString, &settable) == .success,
       settable.boolValue {
        requestedByAX = AXUIElementSetAttributeValue(field, kAXFocusedAttribute as CFString, kCFBooleanTrue) == .success
    }
    guard requestedByAX || clickLabeledElement(field) else { return false }
    var focusVerified = false
    for attempt in 0..<8 {
        let focused = [attribute(process, kAXFocusedUIElementAttribute),
                       attribute(AXUIElementCreateSystemWide(), kAXFocusedUIElementAttribute)].compactMap { $0 }
        let matches = focused.contains { CFGetTypeID($0) == AXUIElementGetTypeID() && CFEqual($0, field) }
        let fieldReportsFocus = attribute(field, kAXFocusedAttribute) as? Bool == true
        if (matches || fieldReportsFocus),
           NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier {
            focusVerified = true
            break
        }
        if attempt == 3 && requestedByAX { _ = clickLabeledElement(field) }
        Thread.sleep(forTimeInterval: 0.15)
    }
    guard focusVerified else {
        print("The unique enabled secure stock Password field did not acquire verified focus. AX focus request \(requestedByAX)")
        return false
    }
    key(0, flags: .maskCommand)
    key(51)
    for character in password { key(keys[character]!) }
    guard let (_, _, finish) = protectedVNCControls(expectedValue: 1) else { return false }
    return press(finish)
}

let keys: [Character: CGKeyCode] = ["a":0,"s":1,"d":2,"f":3,"h":4,"g":5,"z":6,"x":7,
    "c":8,"v":9,"b":11,"q":12,"w":13,"e":14,"r":15,"y":16,"t":17,"1":18,"2":19,"3":20,
    "4":21,"6":22,"5":23,"9":25,"7":26,"8":28,"0":29,"o":31,"u":32,"i":34,"p":35,
    "l":37,"j":38,"k":40,"n":45,"m":46," ":49]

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
    let addControls = ["Add Controls...", "Add Controls…", "Add Controls"]
    guard clickVisibleLabel(addControls) || pressVisible(systemSettings, addControls) else { return 4 }
    Thread.sleep(forTimeInterval: 1)
    let switching = ["Fast User Switching"]
    guard clickVisibleLabel(switching) || pressVisible(systemSettings, switching) else { return 5 }
    Thread.sleep(forTimeInterval: 1)
    let add = ["Add to Control Center", "Add to Control Centre", "Add to Menu Bar"]
    guard clickVisibleLabel(add) || pressVisible(systemSettings, add) else { return 6 }
    _ = pressVisible(systemSettings, ["Done"], attempts: 4)
    return chooseAccountFromControlCenter() ? 0 : 7
}

func sequoiaControlCenterWindow() -> CGRect? {
    guard ProcessInfo.processInfo.operatingSystemVersion.majorVersion == 15,
          let app = NSWorkspace.shared.frontmostApplication, app.bundleIdentifier == systemSettings else { return nil }
    let settings = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(settings, 0.5)
    let windows = (attribute(settings, kAXWindowsAttribute) as? [AXUIElement] ?? []).filter {
        attribute($0, kAXRoleAttribute) as? String == kAXWindowRole
    }
    guard windows.count == 1, let window = windows.first,
          attribute(window, kAXTitleAttribute) as? String == "Control Center",
          let frame = accessibleFrame(window), frame.width > 450, frame.height > 360,
          CGDisplayBounds(CGMainDisplayID()).contains(frame) else { return nil }
    return frame
}

func sequoiaScrollControlCenter() -> Bool {
    guard let frame = sequoiaControlCenterWindow() else { return false }
    let words = screenshotWords().map { ($0.0, screenPoint($0.1)) }.filter {
        frame.contains($0.1) && $0.1.x > frame.minX + frame.width * 0.28
    }
    guard let header = words.first(where: { $0.0 == "Control Center Modules" }),
          let other = words.first(where: { $0.0 == "Other Modules" }),
          abs(header.1.y - (frame.minY + 64)) < 20,
          abs(other.1.y - (frame.maxY - 70)) < 27,
          (690...750).contains(frame.width), (596...670).contains(frame.height) else { return false }
    // The photographed right pane has its visible scrollbar seven points inside the window.
    let thumb = CGPoint(x: frame.maxX - 7, y: frame.minY + 170)
    let destination = CGPoint(x: thumb.x, y: thumb.y + 224)
    mouseDrag(from: thumb, to: destination)
    return true
}

func sequoiaOpenUserSwitchMenuSetting() -> Bool {
    guard let frame = sequoiaControlCenterWindow() else { return false }
    let words = screenshotWords().map { ($0.0, screenPoint($0.1)) }.filter {
        frame.contains($0.1) && $0.1.x > frame.minX + frame.width * 0.28
    }
    guard let title = words.first(where: { ["Fast User Switching", "• Fast User Switching"].contains($0.0) }),
          let setting = words.first(where: {
              $0.0 == "Show in Menu Bar" && (24...62).contains($0.1.y - title.1.y)
                  && abs($0.1.x - title.1.x) < 36
          }) else {
        return false
    }
    guard let value = words.first(where: {
        ["Don't Show", "Don’t Show", "Don't Show C", "Don't Show in Menu Bar", "Don’t Show in Menu Bar",
         "Full Name", "Account Name", "Icon"].contains($0.0)
            && abs($0.1.y - setting.1.y) < 14 && $0.1.x > setting.1.x + 80
    }) else { return false }
    mouseClick(CGPoint(x: frame.maxX - 40, y: value.1.y))
    return true
}

func sequoiaChooseAccountNameDisplay() -> Bool {
    guard let path = environment["RD_QA_STOCK_SHARING_FRAME"],
          let app = NSWorkspace.shared.frontmostApplication, app.bundleIdentifier == systemSettings else { return false }
    let windows = (CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
                   as? [[String: Any]] ?? []).compactMap { surface -> CGRect? in
        guard surface[kCGWindowOwnerPID as String] as? Int == Int(app.processIdentifier),
              surface[kCGWindowLayer as String] as? Int == 0,
              let bounds = surface[kCGWindowBounds as String] as? NSDictionary,
              let frame = CGRect(dictionaryRepresentation: bounds),
              (690...750).contains(frame.width), (596...670).contains(frame.height) else { return nil }
        return frame
    }
    guard windows.count == 1, let frame = windows.first else {
        print("The popup test could not verify a single matching Settings surface.")
        return false
    }
    let words = recognizedWords(in: URL(fileURLWithPath: path)).map { ($0.0, screenPoint($0.1)) }
    let controls = words.filter { frame.contains($0.1) && $0.1.x > frame.maxX - 122 }
    let account = controls.filter { $0.0 == "Account Name" }
    let off = controls.filter { $0.0.replacingOccurrences(of: "’", with: "'").hasSuffix("Don't Show") }
    guard account.count == 1, off.count == 1, let target = account.first?.1, let previous = off.first?.1,
          (421...471).contains(previous.y - frame.minY), (34...58).contains(target.y - previous.y),
          abs(target.x - previous.x) < 34 else {
        print("The verified Settings surface did not expose one Account Name label below its off choice.")
        return false
    }
    mouseClick(target)
    return true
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

func confirmVisualTestAccountPasswordPrompt() -> Bool {
    let words = screenshotWords()
    guard let account = words.first(where: { accountLabels.contains($0.0) })?.1,
          let password = words.first(where: { $0.0 == "Enter Password" })?.1,
          account.midY > password.midY, account.midY - password.midY < 0.2,
          abs(account.midX - password.midX) < 0.25 else { return false }
    mouseClick(screenPoint(password))
    return true
}

switch action {
case "preflight":
    break
case "lock":
    key(12, flags: [.maskControl, .maskCommand])
case "wake":
    key(56)
case "open-menu-bar":
    guard let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: systemSettings),
          NSWorkspace.shared.open(url) else { exit(2) }
    Thread.sleep(forTimeInterval: 1.1)
    guard pressVisible(systemSettings, ["Menu Bar"], attempts: 9) else { exit(3) }
case "select-visible-menu-bar":
    let words = screenshotWords()
    if words.contains(where: { $0.0 == "Menu Bar" && $0.1.minX > 0.4 && $0.1.midY > 0.70 }) { break }
    guard let sidebar = words.first(where: { $0.0 == "Menu Bar" && $0.1.minX < 0.4 })?.1 else { exit(1) }
    mouseClick(screenPoint(sidebar))
case "menu-bar-content-ready":
    guard visibleLabel(["Menu Bar Controls", "Add Controls...", "Add Controls…", "Add Controls"]) != nil else {
        exit(1)
    }
case "open-control-center":
    if pressVisible(controlCenter, ["Control Center", "Control Centre"], attempts: 2) { break }
    key(8, flags: [.maskSecondaryFn])
case "sequoia-control-center-visible":
    guard sequoiaControlCenterWindow() != nil else { exit(1) }
case "sequoia-control-center-scroll":
    guard sequoiaScrollControlCenter() else { exit(1) }
case "sequoia-user-switch-menu-setting":
    guard sequoiaOpenUserSwitchMenuSetting() else { exit(1) }
case "sequoia-user-switch-show-name":
    guard sequoiaChooseAccountNameDisplay() else { exit(1) }
case "sequoia-open-user-switcher":
    guard let current = environment["RD_QA_INITIAL_CONSOLE"], current.hasPrefix("runner"),
          let path = environment["RD_QA_STOCK_SHARING_FRAME"] else { exit(1) }
    let words = sequoiaReadStatusMenu(in: URL(fileURLWithPath: path), height: 25)
    let menu = words.filter { $0.0 == current && (3...22).contains($0.1.y) }
    guard menu.count == 1, let point = menu.first?.1 else { exit(1) }
    mouseClick(point)
case "sequoia-choose-disposable-account":
    guard let path = environment["RD_QA_STOCK_SHARING_FRAME"] else { exit(1) }
    let words = sequoiaReadStatusMenu(in: URL(fileURLWithPath: path), height: 270)
    let accounts = words.filter { accountLabels.contains($0.0) && $0.1.y > 25 }
    if accounts.count == 1, let account = accounts.first?.1,
       let row = words.first(where: { $0.0.hasPrefix("Login Window") && $0.1.y > account.y
                                     && abs($0.1.x - account.x) < 100 })?.1 {
        let point = CGPoint(x: account.x, y: row.y - 87)
        print("selected-disposable-avatar \(Int(point.x)),\(Int(point.y))")
        mouseClick(point)
        break
    }
    let verifiedPrefix = environment["RD_QA_CONFIRMED_UNIQUE_ACCOUNT_PREFIX"] == "Remote Desktop C"
    let caption = words.filter {
        (1473...1542).contains($0.1.x)
            && (($0.0 == "Remote" && (86...112).contains($0.1.y))
                || (["Desktop C...", "Desktop C…", "Remote Desktop C...", "Remote Desktop C…"].contains($0.0)
                    && (91...130).contains($0.1.y)))
    }
    let loginWindow = words.filter { $0.0.hasPrefix("Login Window") && (138...168).contains($0.1.y)
                                     && (1434...1520).contains($0.1.x) }
    print("Stock chooser evidence: unique directory prefix \(verifiedPrefix), full test labels \(accounts.count), "
        + "tile text matches \(caption.count), login-window rows \(loginWindow.count).")
    guard verifiedPrefix, accounts.isEmpty, let tile = caption.first?.1, loginWindow.count == 1,
          let row = loginWindow.first?.1, caption.allSatisfy({ abs($0.1.x - tile.x) < 16 }),
          (19...78).contains(row.y - tile.y) else { exit(1) }
    let point = CGPoint(x: tile.x, y: row.y - 87)
    print("selected-disposable-avatar \(Int(point.x)),\(Int(point.y))")
    mouseClick(point)
case "stock-retained-frame-test-account-prompt":
    guard let path = environment["RD_QA_STOCK_SHARING_FRAME"] else { exit(1) }
    let words = recognizedWords(in: URL(fileURLWithPath: path))
    guard let account = words.first(where: { accountLabels.contains($0.0) })?.1,
          let password = words.first(where: { $0.0 == "Enter Password" })?.1,
          account.midY > password.midY, account.midY - password.midY < 0.18,
          abs(account.midX - password.midX) < 0.13 else { exit(1) }
    let point = screenPoint(password)
    print("\(Int(point.x)),\(Int(point.y))")
case "click-control-center-icon":
    // The stock 1024×768 xcode-27 runner screenshot showed the icon at (854, 15).
    let display = CGDisplayBounds(CGMainDisplayID())
    guard let menu = visibleLabel(["Finder", "System Settings"]), menu.midY > 0.94 else { exit(1) }
    if display.width == 1024 && display.height == 768 {
        mouseClick(CGPoint(x: display.minX + 854, y: display.minY + 15))
    } else if display.width == 1920 && display.height == 1080 {
        mouseClick(CGPoint(x: display.minX + 1752, y: display.minY + 15))
    } else { exit(1) }
case "click-stock-edit-controls":
    let display = CGDisplayBounds(CGMainDisplayID())
    let words = screenshotWords()
    let hasControlCenter = words.contains(where: {
        ["Display", "Sound", "AirDrop", "Not Playing", "System recently"].contains($0.0) && $0.1.midX > 0.78
    })
    guard display.width == 1920, display.height == 1080, hasControlCenter else { exit(1) }
    // Both captured Intel Control Center panels place the Edit Controls button at this point.
    mouseClick(CGPoint(x: display.minX + 1760, y: display.minY + 542))
case "scroll-menu-bar":
    let args = CommandLine.arguments.dropFirst(2)
    guard let direction = args.first, ["top", "bottom"].contains(direction),
          let header = screenshotWords().first(where: {
              $0.0 == "Menu Bar" && $0.1.minX > 0.4 && $0.1.midY > 0.70
          })?.1 else { exit(1) }
    let display = CGDisplayBounds(CGMainDisplayID())
    let headerPoint = screenPoint(header)
    let point = CGPoint(x: headerPoint.x + 210, y: headerPoint.y + 370)
    guard display.contains(point) else { exit(1) }
    CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: point,
            mouseButton: .left)?.post(tap: .cghidEventTap)
    for _ in 0..<4 {
        let scroll = CGEvent(scrollWheelEvent2Source: source, units: .pixel, wheelCount: 1,
                             wheel1: direction == "bottom" ? -520 : 520, wheel2: 0, wheel3: 0)
        scroll?.location = point
        scroll?.post(tap: .cghidEventTap)
        Thread.sleep(forTimeInterval: 0.12)
    }
case "toggle-user-switch-checkbox":
    let words = screenshotWords()
    let display = CGDisplayBounds(CGMainDisplayID())
    guard let row = words.first(where: { $0.0.contains("Fast User Switching") })?.1,
          row.minX > 0.42, row.minX < 0.62 else {
        guard display.width == 1024, display.height == 768,
              words.contains(where: { $0.0 == "Menu Bar" || $0.0.contains("Text Input") }) else { exit(1) }
        // Both pre-credential runner screenshots put this unchanged Settings checkbox here.
        mouseClick(CGPoint(x: display.minX + 415, y: display.minY + 415))
        break
    }
    // The 26.7.2 Settings screenshot places the separate checkbox 43 px left of the row text.
    mouseClick(screenPoint(CGRect(x: row.minX - 43.0 / display.width, y: row.midY, width: 0, height: 0)))
case "open-user-switch-display-popup":
    let words = directUserSwitchingRow()
    let display = CGDisplayBounds(CGMainDisplayID())
    guard let row = words.first(where: { $0.0 == "Fast User Switching" })?.1,
          let icon = words.first(where: { $0.0 == "Icon" && abs($0.1.midY - row.midY) < 0.018 })?.1,
          icon.maxX > 0.60, icon.maxX < 0.86 else {
        guard display.width == 1024, display.height == 768,
              visibleLabel(["Menu Bar", "Text Input"]) != nil else { exit(1) }
        mouseClick(CGPoint(x: display.minX + 830, y: display.minY + 415))
        break
    }
    // The screenshot shows the popup's button 22 px to the right of the Icon label.
    mouseClick(screenPoint(CGRect(x: icon.maxX + 22.0 / display.width, y: icon.midY, width: 0, height: 0)))
case "choose-gallery-label":
    let labels = Array(CommandLine.arguments.dropFirst(2))
    guard !labels.isEmpty else { exit(1) }
    for bundle in [systemSettings, controlCenter] {
        if pressVisible(bundle, labels, attempts: 2) { exit(0) }
        if let element = findControl(in: bundle, named: labels), clickLabeledElement(element) { exit(0) }
    }
    exit(1)
case "search-gallery-fast-switch":
    let display = CGDisplayBounds(CGMainDisplayID())
    if display.width == 1920 && display.height == 1080 {
        // Two before/after screenshots show this unchanged focused Search Controls field on Intel.
        mouseClick(CGPoint(x: display.minX + 710, y: display.minY + 80))
    } else if let field = visibleLabel(["Search Controls"]) {
        mouseClick(screenPoint(field))
    } else { exit(1) }
    key(0, flags: .maskCommand)
    for character in "fast user switching" {
        guard let code = keys[character] else { exit(1) }
        key(code)
    }
case "drag-gallery-user-switch":
    let display = CGDisplayBounds(CGMainDisplayID())
    let words = screenshotWords()
    guard let done = words.first(where: { $0.0 == "Done" })?.1 else { exit(1) }
    let rightPane = words.filter { $0.1.midX > done.midX - 470 / display.width
        && $0.1.midX < done.midX && $0.1.midY > done.midY }
    let caption = rightPane.first(where: { word in
        word.0 == "Fast User" && rightPane.contains(where: {
            $0.0 == "Switching" && abs($0.1.midX - word.1.midX) < 0.03
            && word.1.midY > $0.1.midY && word.1.midY - $0.1.midY < 0.05
        })
    })?.1
    let heading = rightPane.first(where: { $0.0 == "Fast User Switching" && $0.1.midY > 0.85 })?.1
    let tile: CGPoint
    if let caption {
        let label = screenPoint(caption)
        tile = CGPoint(x: label.x, y: label.y - 47)
    } else if let heading {
        let header = screenPoint(heading)
        tile = CGPoint(x: header.x + 55, y: header.y + 61)
    } else { exit(1) }
    // The captured gallery calls out dragging controls into the menu bar.
    let menuBar = CGPoint(x: display.maxX - 284, y: display.minY + 15)
    guard display.contains(tile), display.contains(menuBar) else { exit(1) }
    mouseDrag(from: tile, to: menuBar)
case "menu-bar-switch":
    let display = CGDisplayBounds(CGMainDisplayID())
    if display.width == 1920 && display.height == 1080,
       environment["RD_QA_USE_CONTROL_CENTER_MENU"] == "1" {
        // The captured Intel menu bar gained this icon-only item after the stock gallery drag.
        mouseClick(CGPoint(x: display.minX + 1684, y: display.minY + 15))
        break
    }
    if pressVisible(controlCenter, ["Fast User Switching", "User Switching"], attempts: 2) { break }
    guard let box = visibleLabel(["Anka"]), box.midY > 0.94 else { exit(1) }
    mouseClick(screenPoint(box))
case "select-truncated-test-account":
    let display = CGDisplayBounds(CGMainDisplayID())
    let words = screenshotWords()
    let menuVisible = words.contains(where: { $0.0.hasPrefix("Login Window") && $0.1.midX > 0.70 })
    let testTileVisible = words.contains(where: {
        ($0.0 == "Remote" || $0.0.hasPrefix("Remote Desktop C") || $0.0.hasPrefix("Desktop C"))
            && $0.1.midX > 0.72 && $0.1.midX < 0.81 && $0.1.midY > 0.85
    })
    guard display.width == 1920, display.height == 1080, menuVisible, testTileVisible else { exit(1) }
    // The current drawer shows the uniquely verified test account's truncated name under this tile.
    mouseClick(CGPoint(x: display.minX + 1480, y: display.minY + 70))
case "visual-click":
    let labels = Array(CommandLine.arguments.dropFirst(2))
    guard !labels.isEmpty, clickVisibleLabel(labels) else { exit(1) }
case "stock-sharing-visible":
    guard stockSharingPoints() != nil else { exit(1) }
case "recover-verified-settings-window":
    guard recoverVerifiedSettingsWindow() else { exit(1) }
case "stock-sharing-toggle":
    guard let (toggle, _) = stockSharingPoints() else { exit(1) }
    mouseClick(toggle)
case "stock-sharing-ax-visible":
    guard verifiedStockSharingSwitch() != nil else { exit(1) }
case "stock-sharing-ax-toggle":
    guard let control = verifiedStockSharingSwitch(), press(control) else { exit(1) }
case "stock-sharing-ax-turn-off":
    guard let control = verifiedStockSharingSwitch(expectedValue: 1), press(control) else { exit(1) }
case "stock-sharing-ax-information":
    guard openVerifiedStockSharingInformation() else { exit(1) }
case "stock-sharing-access-state":
    describeStockSharingAccess()
case "stock-sharing-enable-password-mode":
    guard let (toggle, _, _) = protectedVNCControls(expectedValue: 0), press(toggle) else { exit(1) }
case "stock-sharing-verify-password-mode":
    guard protectedVNCControls(expectedValue: 1) != nil else { exit(1) }
case "stock-sharing-set-private-vnc-password":
    guard setPrivateStockVNCPassword() else { exit(1) }
case "stock-sharing-close-information":
    guard NSWorkspace.shared.frontmostApplication?.bundleIdentifier == systemSettings,
          let done = findControl(in: systemSettings, named: ["Done"], pressable: true),
          attribute(done, kAXRoleAttribute) as? String == kAXButtonRole,
          press(done) else { exit(1) }
case "verified-console-locked":
    let entry = IORegistryEntryFromPath(kIOMainPortDefault, "IOService:/")
    defer { IOObjectRelease(entry) }
    guard entry != 0,
          let sessions = IORegistryEntryCreateCFProperty(entry, "IOConsoleUsers" as CFString,
                     kCFAllocatorDefault, 0)?.takeRetainedValue() as? [[String: Any]],
          sessions.contains(where: { ($0["kCGSSessionUserIDKey"] as? NSNumber)?.uint32Value == getuid()
              && ($0["CGSSessionScreenIsLocked"] as? Bool) == true }) else { exit(1) }
case "stock-sharing-information":
    guard let (_, information) = stockSharingPoints() else { exit(1) }
    mouseClick(information)
case "switch-to-test-account":
    guard let current = environment["RD_QA_INITIAL_CONSOLE"], current.hasPrefix("runner") else { exit(1) }
    exit(openUserSwitcher())
case "confirm-test-account-prompt":
    if confirmVisualTestAccountPasswordPrompt() { break }
    guard environment["RD_QA_VISUAL_LOGIN_REQUIRED"] != "1",
          confirmTestAccountPasswordPrompt() else { exit(1) }
case "unlock":
    guard let path = environment["RD_QA_HOSTED_LOGIN_FILE"],
          let credential = try? String(contentsOfFile:path,encoding:.utf8), credential.count >= 16,
          credential.allSatisfy({ $0 != " " && keys[$0] != nil }) else {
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
