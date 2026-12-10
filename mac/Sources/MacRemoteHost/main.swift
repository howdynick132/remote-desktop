import AppKit
import ScreenCaptureKit
import CoreMedia
import CoreGraphics
import ApplicationServices
import RemoteCore
import Darwin
import IOKit

let root = URL(fileURLWithPath: ProcessInfo.processInfo.environment["REMOTE_DESKTOP_ROOT"] ??
    Bundle.main.bundleURL.deletingLastPathComponent().deletingLastPathComponent().path)
let tokenURL = root.appendingPathComponent("config/host-token")
let hostPort: UInt16 = 6191
let sessionLock = NSLock()
var observedLocked = false
var lockCache = false
var lockCacheAt = Date.distantPast

func screenLocked() -> Bool {
    sessionLock.lock()
    let observed = observedLocked
    if Date().timeIntervalSince(lockCacheAt) < 0.5 { let result = observed || lockCache; sessionLock.unlock(); return result }
    sessionLock.unlock()
    if observed { return true }
    let entry = IORegistryEntryFromPath(kIOMainPortDefault, "IOService:/")
    defer { IOObjectRelease(entry) }
    if entry != 0, let value = IORegistryEntryCreateCFProperty(entry, "IOConsoleUsers" as CFString, kCFAllocatorDefault, 0)?.takeRetainedValue(),
       let sessions = value as? [[String: Any]] {
        let result = sessions.contains { ($0["kCGSSessionUserIDKey"] as? NSNumber)?.uint32Value == getuid()
            && ($0["CGSSessionScreenIsLocked"] as? Bool == true) }
        sessionLock.lock(); lockCache = result; lockCacheAt = Date(); sessionLock.unlock(); return result
    }
    return false
}

func desktopAvailable() -> Bool {
    guard let session = CGSessionCopyCurrentDictionary() as? [String: Any] else { return false }
    return (session["kCGSSessionOnConsoleKey"] as? Bool == true)
        && (session["kCGSessionLoginDoneKey"] as? Bool == true)
        && !(session["CGSSessionScreenIsLocked"] as? Bool ?? false) && !screenLocked()
        && (session["kCGSSessionUserIDKey"] as? NSNumber)?.uint32Value == getuid()
}

func permissionStatus() -> [String: Any] {
    let screen = CGPreflightScreenCaptureAccess(), input = AXIsProcessTrusted(), desktop = desktopAvailable()
    let reason = !desktop ? "The Mac is locked or logged out. Sign in locally first." :
        !screen ? "Screen Recording permission is required for Mac Remote Desktop. No permission dialog was opened." :
        !input ? "Accessibility permission is required for Mac Remote Desktop. No permission dialog was opened." : "Ready"
    return ["type": "status", "screenRecording": screen, "accessibility": input, "desktop": desktop,
            "ready": screen && input && desktop, "message": reason, "cursorProtocol": 1]
}

final class Peer {
    let fd: Int32
    private let lock = NSLock()
    private var closed = false
    private let mediaQueue = DispatchQueue(label: "remote.media.write", qos: .userInitiated)
    private let mediaLock = NSLock()
    private var pendingMediaBytes = 0
    private var pendingMediaPackets = 0
    private var mediaClosed = false
    init(_ fd: Int32) {
        self.fd = fd
        var one: Int32 = 1; setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout.size(ofValue: one)))
        var timeout = timeval(tv_sec: 2, tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, socklen_t(MemoryLayout.size(ofValue: timeout)))
        timeout.tv_sec = 15
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout.size(ofValue: timeout)))
    }
    func send(_ packet: Data) {
        let data = framed(packet)
        lock.lock(); defer { lock.unlock() }
        if closed { return }
        data.withUnsafeBytes { bytes in
            var offset = 0
            while offset < data.count {
                let size = Darwin.write(fd, bytes.baseAddress!.advanced(by: offset), data.count - offset)
                if size <= 0 { closed = true; Darwin.shutdown(fd, SHUT_RDWR); break }
                offset += size
            }
        }
    }
    // Capture and VideoToolbox callbacks must never wait behind a slow socket.
    // Preserve packet/GOP ordering; if media becomes stale, close the stream
    // instead of replaying old frames or dropping arbitrary H264 deltas.
    func sendMedia(_ packet: Data) {
        let size = packet.count + 4
        let enqueued = ProcessInfo.processInfo.systemUptime
        mediaLock.lock()
        if mediaClosed { mediaLock.unlock(); return }
        if size > 4 * 1024 * 1024 || pendingMediaBytes + size > 4 * 1024 * 1024 || pendingMediaPackets >= 256 {
            mediaClosed = true
            mediaLock.unlock()
            close()
            return
        }
        pendingMediaBytes += size
        pendingMediaPackets += 1
        mediaLock.unlock()
        mediaQueue.async { [self] in
            defer {
                mediaLock.lock()
                pendingMediaBytes -= size
                pendingMediaPackets -= 1
                mediaLock.unlock()
            }
            if ProcessInfo.processInfo.systemUptime - enqueued > 0.75 { close(); return }
            send(packet)
        }
    }
    func line() -> [String: Any]? {
        var bytes = [UInt8](), byte: UInt8 = 0
        while bytes.count < 16384 {
            if Darwin.read(fd, &byte, 1) != 1 { return nil }
            if byte == 10 { return (try? JSONSerialization.jsonObject(with: Data(bytes))) as? [String: Any] }
            bytes.append(byte)
        }
        return nil
    }
    func close() {
        mediaLock.lock(); mediaClosed = true; mediaLock.unlock()
        // Interrupt a blocked write before waiting for its lock.
        Darwin.shutdown(fd, SHUT_RDWR)
        lock.lock(); closed = true; lock.unlock()
    }
    deinit { Darwin.close(fd) }
}

final class Input {
    var keys = Set<CGKeyCode>(), buttons = Set<Int>()
    var bounds = CGDisplayBounds(CGMainDisplayID())
    var point = CGPoint.zero
    func flags(_ value: [String: Any]) -> CGEventFlags {
        var result: CGEventFlags = []
        if value["meta"] as? Bool == true { result.insert(.maskCommand) }
        if value["ctrl"] as? Bool == true { result.insert(.maskControl) }
        if value["alt"] as? Bool == true { result.insert(.maskAlternate) }
        if value["shift"] as? Bool == true { result.insert(.maskShift) }; return result
    }
    func postKey(_ code: CGKeyCode, _ down: Bool, _ flags: CGEventFlags = []) {
        let event = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: down)
        event?.flags = CGEventFlags(rawValue: remoteKeyboardFlags(for: code, modifiers: flags.rawValue))
        event?.post(tap: .cghidEventTap)
    }
    func key(_ code: CGKeyCode, _ down: Bool, _ flags: CGEventFlags = []) {
        postKey(code, down, flags)
        if down { keys.insert(code) } else { keys.remove(code) }
    }
    func handle(_ message: [String: Any]) {
        guard AXIsProcessTrusted(), desktopAvailable() else { release(); return }
        switch message["type"] as? String {
        case "key":
            guard let number = message["code"] as? Int, (0...127).contains(number) else { return }
            key(CGKeyCode(number), message["down"] as? Bool == true, flags(message))
        case "pointer":
            let x = max(0, min(1, message["x"] as? Double ?? 0)), y = max(0, min(1, message["y"] as? Double ?? 0))
            point = CGPoint(x: bounds.minX + x * bounds.width, y: bounds.minY + y * bounds.height)
            let button = max(0, min(2, message["button"] as? Int ?? 0))
            let cgButton: CGMouseButton = button == 2 ? .right : button == 1 ? .center : .left
            let action = message["action"] as? String ?? "move"
            let type: CGEventType
            if action == "down" { buttons.insert(button); type = button == 0 ? .leftMouseDown : button == 2 ? .rightMouseDown : .otherMouseDown }
            else if action == "up" { buttons.remove(button); type = button == 0 ? .leftMouseUp : button == 2 ? .rightMouseUp : .otherMouseUp }
            else { type = buttons.contains(0) ? .leftMouseDragged : buttons.contains(2) ? .rightMouseDragged : buttons.contains(1) ? .otherMouseDragged : .mouseMoved }
            let event = CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: point, mouseButton: cgButton)
            event?.flags = flags(message); event?.post(tap: .cghidEventTap)
        case "scroll":
            let x = Int32(max(-2000, min(2000, message["dx"] as? Double ?? 0)))
            let y = Int32(max(-2000, min(2000, message["dy"] as? Double ?? 0)))
            CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2, wheel1: -y, wheel2: -x, wheel3: 0)?.post(tap: .cghidEventTap)
        case "space":
            let code: CGKeyCode
            switch message["direction"] as? String {
            case "left": code = 123
            case "right": code = 124
            case "mission": code = 126
            default: return
            }
            // The browser chord can already have Control held. Do not release
            // it or pass Alt/Shift through to the system's Control+Arrow.
            let needsControl = !keys.contains(59) && !keys.contains(62)
            if needsControl { postKey(59, true, .maskControl) }
            postKey(code, true, .maskControl)
            postKey(code, false, .maskControl)
            if needsControl { postKey(59, false) }
        case "release": release()
        default: break
        }
    }
    func release() {
        for code in keys { CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: false)?.post(tap: .cghidEventTap) }
        keys.removeAll()
        for button in buttons {
            let type: CGEventType = button == 0 ? .leftMouseUp : button == 2 ? .rightMouseUp : .otherMouseUp
            CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: point,
                mouseButton: button == 2 ? .right : button == 1 ? .center : .left)?.post(tap: .cghidEventTap)
        }
        buttons.removeAll()
    }
}

final class Capture: NSObject, SCStreamOutput, SCStreamDelegate {
    // The sample queue owns all capture state, including the active stream
    // identity. A retired stream may still deliver queued callbacks.
    private var stream: SCStream?, encoder: Encoder?
    private var acceptingSamples = false
    private var cursorHidden: Bool?
    private var geometry: DisplayGeometry?
    let peer: Peer
    let input = Input()
    let queue = DispatchQueue(label: "screen.capture", qos: .userInteractive)
    let inputQueue = DispatchQueue(label: "input.control", qos: .userInteractive)

    private struct DisplayGeometry: Equatable {
        let id: CGDirectDisplayID
        let bounds: CGRect
        let width: Int
        let height: Int
        let modeWidth: Int?
        let modeHeight: Int?

        init() {
            id = CGMainDisplayID()
            bounds = CGDisplayBounds(id)
            width = CGDisplayPixelsWide(id)
            height = CGDisplayPixelsHigh(id)
            let mode = CGDisplayCopyDisplayMode(id)
            modeWidth = mode?.pixelWidth
            modeHeight = mode?.pixelHeight
        }
    }

    init(peer: Peer) { self.peer = peer }

    func start(hidden: Bool, cursorRequestID: Int = 0, initial: Bool = true) async throws {
        guard permissionStatus()["ready"] as? Bool == true else { throw HostError.failed("Permissions or desktop unavailable") }
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        let geometry = DisplayGeometry()
        guard let display = content.displays.first(where: { $0.displayID == geometry.id }) else { throw HostError.failed("No main display") }
        inputQueue.sync { input.bounds = geometry.bounds }
        let config = SCStreamConfiguration()
        config.width = geometry.width - geometry.width % 2
        config.height = geometry.height - geometry.height % 2
        config.minimumFrameInterval = CMTime(value: 1, timescale: 60)
        config.queueDepth = 3
        // Apply the session's policy before ScreenCaptureKit creates any
        // samples. The OS cursor remains available at the physical display.
        config.showsCursor = !hidden
        if #available(macOS 15.0, *) { config.showMouseClicks = false }
        config.pixelFormat = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
        config.capturesAudio = true; config.excludesCurrentProcessAudio = true
        config.sampleRate = 48000; config.channelCount = 2
        let encoder = try Encoder(width: config.width, height: config.height, output: { [weak self] in self?.peer.sendMedia($0) })
        let capture = SCStream(filter: SCContentFilter(display: display, excludingWindows: []), configuration: config, delegate: self)
        try capture.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)
        try capture.addStreamOutput(self, type: .audio, sampleHandlerQueue: queue)
        queue.sync {
            self.encoder = encoder
            self.stream = capture
        }
        try await capture.startCapture()
        queue.sync {
            guard stream === capture else { return }
            self.geometry = geometry
            self.cursorHidden = hidden
            peer.sendMedia(jsonPacket(["type": "cursor", "hidden": hidden, "id": cursorRequestID,
                                       "ok": true, "initial": initial]))
            acceptingSamples = true
        }
    }

    func setCursorHidden(_ hidden: Bool, requestID: Int) async throws {
        if queue.sync(execute: { cursorHidden == hidden }) {
            peer.sendMedia(jsonPacket(["type": "cursor", "hidden": hidden, "id": requestID, "ok": true]))
            return
        }
        // Older viewers issue the command after opening the stream. Recreate
        // capture and encoding so no old-mode sample can follow the new ACK.
        await stopStream()
        try await start(hidden: hidden, cursorRequestID: requestID, initial: false)
    }

    func displayChanged() -> Bool {
        let captured = queue.sync { geometry }
        return captured.map { $0 != DisplayGeometry() } ?? false
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {
        guard acceptingSamples, self.stream === stream, desktopAvailable() else { return }
        if type == .screen, let pixel = sample.imageBuffer {
            let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]]
            guard attachments?.first?[.status] as? Int == SCFrameStatus.complete.rawValue else { return }
            encoder?.encode(pixel, timestamp: CMSampleBufferGetPresentationTimeStamp(sample))
        } else if type == .audio {
            // ScreenCaptureKit supplies non-interleaved Float32 LPCM at the requested sample rate.
            var needed = 0
            CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(sample, bufferListSizeNeededOut: &needed,
                bufferListOut: nil, bufferListSize: 0, blockBufferAllocator: nil, blockBufferMemoryAllocator: nil, flags: 0, blockBufferOut: nil)
            let storage = UnsafeMutableRawPointer.allocate(byteCount: max(needed, 64), alignment: 16)
            defer { storage.deallocate() }
            let list = storage.bindMemory(to: AudioBufferList.self, capacity: 1)
            var block: CMBlockBuffer?
            guard CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(sample, bufferListSizeNeededOut: nil,
                bufferListOut: list, bufferListSize: max(needed, 64), blockBufferAllocator: nil, blockBufferMemoryAllocator: nil,
                flags: 0, blockBufferOut: &block) == noErr else { return }
            let buffers = UnsafeMutableAudioBufferListPointer(list)
            let frames = CMSampleBufferGetNumSamples(sample)
            guard buffers.count >= 1, frames > 0 else { return }
            var pcm = [Float](repeating: 0, count: frames * 2)
            for channel in 0..<2 {
                let b = buffers[min(channel, buffers.count - 1)]
                guard let data = b.mData else { continue }
                let ptr = data.assumingMemoryBound(to: Float.self)
                if b.mNumberChannels >= 2 { for frame in 0..<frames { pcm[frame * 2 + channel] = ptr[frame * Int(b.mNumberChannels) + channel] } }
                else { for frame in 0..<frames { pcm[frame * 2 + channel] = ptr[frame] } }
            }
            var packet = Data([3]); pcm.withUnsafeBytes { packet.append(contentsOf: $0) }; peer.sendMedia(packet)
        }
    }
    func stream(_ stream: SCStream, didStopWithError error: Error) {
        queue.async {
            guard self.stream === stream else { return }
            self.acceptingSamples = false
            self.peer.send(jsonPacket(["type": "error", "message": error.localizedDescription]))
            self.peer.close()
        }
    }

    private func stopStream() async {
        let (stream, encoder) = queue.sync {
            let previous = (self.stream, self.encoder)
            acceptingSamples = false
            self.stream = nil
            self.encoder = nil
            cursorHidden = nil
            geometry = nil
            return previous
        }
        try? await stream?.stopCapture()
        encoder?.finish()
    }

    func stop() async {
        inputQueue.sync { input.release() }
        await stopStream()
    }
}

final class Server {
    let token: String
    var listener: Int32 = -1
    let activeLock = NSLock()
    var active = false
    init(token: String) { self.token = token }
    func run() throws {
        listener = socket(AF_INET, SOCK_STREAM, 0)
        var one: Int32 = 1; setsockopt(listener, SOL_SOCKET, SO_REUSEADDR, &one, socklen_t(MemoryLayout.size(ofValue: one)))
        var address = sockaddr_in(); address.sin_family = sa_family_t(AF_INET); address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        address.sin_port = hostPort.bigEndian; address.sin_addr.s_addr = inet_addr("127.0.0.1")
        let bound = withUnsafePointer(to: &address) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(listener, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
        guard bound == 0, listen(listener, 8) == 0 else { throw HostError.failed("Host port \(hostPort) unavailable") }
        DispatchQueue.global(qos: .userInitiated).async { [self] in
            while true {
                let fd = accept(listener, nil, nil); if fd < 0 { break }
                DispatchQueue.global().async { self.serve(Peer(fd)) }
            }
        }
    }
    func serve(_ peer: Peer) {
        guard let hello = peer.line(), let candidate = hello["token"] as? String,
            candidate.utf8.count == token.utf8.count, zip(candidate.utf8, token.utf8).reduce(UInt8(0), { $0 | ($1.0 ^ $1.1) }) == 0 else { peer.close(); return }
        // Only explicit, authenticated setup actions may open privacy prompts.
        if hello["operation"] as? String == "request-screen-recording" {
            DispatchQueue.main.async { if !CGPreflightScreenCaptureAccess() { _ = CGRequestScreenCaptureAccess() } }
        }
        if hello["operation"] as? String == "request-accessibility" {
            DispatchQueue.main.async {
                if !AXIsProcessTrusted() {
                    _ = AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary)
                }
            }
        }
        peer.send(jsonPacket(permissionStatus()))
        if hello["operation"] as? String != "stream" { peer.close(); return }
        guard permissionStatus()["ready"] as? Bool == true else { peer.close(); return }
        activeLock.lock()
        if active { activeLock.unlock(); peer.send(jsonPacket(["type": "error", "message": "Another browser is connected"])); peer.close(); return }
        active = true; activeLock.unlock()
        let capture = Capture(peer: peer)
        let start = DispatchSemaphore(value: 0)
        let hidden = hello["cursorHidden"] as? Bool ?? true
        Task { do { try await capture.start(hidden: hidden) } catch { peer.send(jsonPacket(["type": "error", "message": "\(error)"])); peer.close() }; start.signal() }
        start.wait()
        let timer = DispatchSource.makeTimerSource(queue: .global())
        timer.schedule(deadline: .now() + 1, repeating: 1)
        timer.setEventHandler {
            if !desktopAvailable() { peer.send(jsonPacket(permissionStatus())); peer.close() }
            else if capture.displayChanged() { peer.close() }
            else { peer.send(jsonPacket(["type": "heartbeat"])) }
        }
        timer.resume()
        while let message = peer.line() {
            if message["type"] as? String == "cursor", let hidden = message["hidden"] as? Bool {
                let updated = DispatchSemaphore(value: 0)
                Task {
                    do { try await capture.setCursorHidden(hidden, requestID: message["id"] as? Int ?? 0) }
                    catch { peer.close() }
                    updated.signal()
                }
                updated.wait()
                continue
            }
            // Input and release/teardown remain serialized, but independently
            // of screen/audio callbacks and blocked media writes.
            capture.inputQueue.sync { capture.input.handle(message) }
        }
        timer.cancel()
        let stop = DispatchSemaphore(value: 0)
        Task { await capture.stop(); stop.signal() }; stop.wait(); peer.close()
        activeLock.lock(); active = false; activeLock.unlock()
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    var server: Server?
    func applicationDidFinishLaunching(_ notification: Notification) {
        DistributedNotificationCenter.default().addObserver(forName: NSNotification.Name("com.apple.screenIsLocked"), object: nil, queue: .main) { _ in
            sessionLock.lock(); observedLocked = true; sessionLock.unlock()
        }
        DistributedNotificationCenter.default().addObserver(forName: NSNotification.Name("com.apple.screenIsUnlocked"), object: nil, queue: .main) { _ in
            sessionLock.lock(); observedLocked = false; lockCacheAt = .distantPast; sessionLock.unlock()
        }
        do {
            let token = try String(contentsOf: tokenURL, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines)
            guard token.count >= 32 else { throw HostError.failed("Missing host token") }
            server = Server(token: token); try server?.run()
        } catch { fputs("Host startup: \(error)\n", stderr); NSApplication.shared.terminate(nil) }
    }
}
let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
let delegate = AppDelegate(); app.delegate = delegate; app.run()
