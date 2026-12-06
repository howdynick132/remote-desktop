import Foundation
import CoreVideo
import RemoteCore
import CoreGraphics

if CommandLine.arguments.contains("--session") {
    let session = CGSessionCopyCurrentDictionary() as? [String: Any] ?? [:]
    for (key, value) in session.sorted(by: { $0.key < $1.key }) { print("\(key)=\(value)") }
    exit(0)
}

// Explicitly synthetic: exercises the hardware codec without accessing a display or requesting TCC.
let destination = CommandLine.arguments.dropFirst().first ?? "/tmp/remote-codec-probe.bin"
FileManager.default.createFile(atPath: destination, contents: nil)
let file = try FileHandle(forWritingTo: URL(fileURLWithPath: destination))
let encoder = try Encoder(width: 1280, height: 720) { packet in try? file.write(contentsOf: framed(packet)) }
for index in 0..<180 {
    var pixel: CVPixelBuffer?
    CVPixelBufferCreate(kCFAllocatorDefault, 1280, 720, kCVPixelFormatType_32BGRA,
        [kCVPixelBufferIOSurfacePropertiesKey: [:]] as CFDictionary, &pixel)
    guard let pixel else { fatalError("pixel allocation") }
    CVPixelBufferLockBaseAddress(pixel, [])
    let pointer = CVPixelBufferGetBaseAddress(pixel)!.assumingMemoryBound(to: UInt32.self)
    let stride = CVPixelBufferGetBytesPerRow(pixel) / 4
    for y in 0..<720 { for x in 0..<1280 {
        let r = UInt32((x + index * 8) % 256), g = UInt32((y + index * 3) % 256)
        pointer[y * stride + x] = 0xff000000 | r << 16 | g << 8 | UInt32(index % 256)
    } }
    CVPixelBufferUnlockBaseAddress(pixel, []); encoder.encode(pixel)
    usleep(16667)
}
encoder.finish(); try file.close()
print("Synthetic hardware H.264 fixture: \(destination), 180 frames; no screen capture")
