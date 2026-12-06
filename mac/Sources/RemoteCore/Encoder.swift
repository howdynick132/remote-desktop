import Foundation
import CoreMedia
import CoreVideo
import VideoToolbox

public enum HostError: Error { case failed(String) }

public func jsonPacket(_ value: [String: Any]) -> Data {
    var packet = Data([1]); packet.append((try? JSONSerialization.data(withJSONObject: value)) ?? Data())
    return packet
}

public func framed(_ packet: Data) -> Data {
    var length = UInt32(packet.count).bigEndian
    var result = Data(bytes: &length, count: 4); result.append(packet); return result
}

/// Hardware-only, no frame reordering. The display's actual mode is never changed.
public final class Encoder {
    private var session: VTCompressionSession?
    private var description: CMFormatDescription?
    private let output: (Data) -> Void
    private var frameIndex: Int64 = 0
    public init(width: Int, height: Int, output: @escaping (Data) -> Void) throws {
        self.output = output
        let spec = [kVTVideoEncoderSpecification_RequireHardwareAcceleratedVideoEncoder: true,
                    kVTVideoEncoderSpecification_EnableLowLatencyRateControl: true] as CFDictionary
        let status = VTCompressionSessionCreate(allocator: nil, width: Int32(width), height: Int32(height),
            codecType: kCMVideoCodecType_H264, encoderSpecification: spec, imageBufferAttributes: nil,
            compressedDataAllocator: nil, outputCallback: { reference, _, status, _, sample in
                guard let reference else { return }
                let encoder = Unmanaged<Encoder>.fromOpaque(reference).takeUnretainedValue()
                guard status == noErr, let sample else {
                    encoder.output(jsonPacket(["type": "error", "message": "Hardware encoding failed: \(status)"])); return
                }
                encoder.encoded(sample)
            }, refcon: Unmanaged.passUnretained(self).toOpaque(), compressionSessionOut: &session)
        guard status == noErr, let session else { throw HostError.failed("Hardware encoder: \(status)") }
        let properties: [CFString: Any] = [
            kVTCompressionPropertyKey_RealTime: true,
            kVTCompressionPropertyKey_AllowFrameReordering: false,
            kVTCompressionPropertyKey_ProfileLevel: kVTProfileLevel_H264_High_AutoLevel,
            kVTCompressionPropertyKey_ExpectedFrameRate: 60,
            kVTCompressionPropertyKey_MaxKeyFrameInterval: 60,
            kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration: 1,
            kVTCompressionPropertyKey_AverageBitRate: 24_000_000
        ]
        for (key, value) in properties {
            let result = VTSessionSetProperty(session, key: key, value: value as CFTypeRef)
            if result != noErr { fputs("Encoder property \(key): \(result)\n", stderr) }
        }
        guard VTCompressionSessionPrepareToEncodeFrames(session) == noErr else {
            throw HostError.failed("Cannot prepare hardware encoder")
        }
    }
    public func encode(_ pixel: CVPixelBuffer, timestamp: CMTime? = nil, key: Bool = false) {
        guard let session else { return }
        let time = timestamp ?? CMTime(value: frameIndex, timescale: 60)
        frameIndex += 1
        let options = (key || frameIndex % 60 == 1) ? [kVTEncodeFrameOptionKey_ForceKeyFrame: true] as CFDictionary : nil
        let result = VTCompressionSessionEncodeFrame(session, imageBuffer: pixel, presentationTimeStamp: time,
            duration: CMTime(value: 1, timescale: 60), frameProperties: options, sourceFrameRefcon: nil, infoFlagsOut: nil)
        if result != noErr { output(jsonPacket(["type": "error", "message": "Hardware encode submission failed: \(result)"])) }
    }
    private func encoded(_ sample: CMSampleBuffer) {
        guard let format = CMSampleBufferGetFormatDescription(sample), let buffer = CMSampleBufferGetDataBuffer(sample) else { return }
        let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false) as? [[CFString: Any]]
        let key = !(attachments?.first?[kCMSampleAttachmentKey_NotSync] as? Bool ?? false)
        // Repeat decoder configuration on each keyframe for recovery after dropped queues/reconnects.
        if key {
            var spsPointer: UnsafePointer<UInt8>?, ppsPointer: UnsafePointer<UInt8>?
            var spsSize = 0, ppsSize = 0, count = 0, nalSize: Int32 = 0
            guard CMVideoFormatDescriptionGetH264ParameterSetAtIndex(format, parameterSetIndex: 0, parameterSetPointerOut: &spsPointer,
                parameterSetSizeOut: &spsSize, parameterSetCountOut: &count, nalUnitHeaderLengthOut: &nalSize) == noErr,
                CMVideoFormatDescriptionGetH264ParameterSetAtIndex(format, parameterSetIndex: 1, parameterSetPointerOut: &ppsPointer,
                parameterSetSizeOut: &ppsSize, parameterSetCountOut: nil, nalUnitHeaderLengthOut: nil) == noErr,
                let spsPointer, let ppsPointer, spsSize >= 4 else { return }
            let sps = Data(bytes: spsPointer, count: spsSize), pps = Data(bytes: ppsPointer, count: ppsSize)
            var avcc = Data([1, sps[1], sps[2], sps[3], 0xff, 0xe1, UInt8(spsSize >> 8), UInt8(spsSize & 255)])
            avcc.append(sps); avcc.append(contentsOf: [1, UInt8(ppsSize >> 8), UInt8(ppsSize & 255)]); avcc.append(pps)
            let dimensions = CMVideoFormatDescriptionGetDimensions(format)
            output(jsonPacket(["type": "config", "codec": String(format: "avc1.%02X%02X%02X", sps[1], sps[2], sps[3]),
                "description": avcc.base64EncodedString(), "width": dimensions.width, "height": dimensions.height]))
        }
        var length = 0, pointer: UnsafeMutablePointer<Int8>?
        guard CMBlockBufferGetDataPointer(buffer, atOffset: 0, lengthAtOffsetOut: nil, totalLengthOut: &length, dataPointerOut: &pointer) == noErr,
              let pointer else { return }
        var stamp = UInt64(max(0, CMTimeGetSeconds(CMSampleBufferGetPresentationTimeStamp(sample))) * 1_000_000).bigEndian
        var packet = Data([2, key ? 1 : 0]); packet.append(Data(bytes: &stamp, count: 8))
        packet.append(Data(bytes: pointer, count: length)); output(packet)
    }
    public func finish() {
        if let session { VTCompressionSessionCompleteFrames(session, untilPresentationTimeStamp: .invalid) }
    }
    deinit { if let session { VTCompressionSessionInvalidate(session) } }
}
