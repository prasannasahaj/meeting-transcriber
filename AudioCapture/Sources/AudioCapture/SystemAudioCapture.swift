import Foundation
import ScreenCaptureKit
import CoreMedia

/// Captures system-wide audio using ScreenCaptureKit.
/// Requires Screen Recording permission in System Settings → Privacy & Security.
final class SystemAudioCapture: NSObject, SCStreamOutput, @unchecked Sendable {
    private var stream: SCStream?
    private let mixer: AudioMixer
    private let sampleRate: Int
    private let captureQueue = DispatchQueue(label: "SystemAudioCapture", qos: .userInteractive)

    init(mixer: AudioMixer, sampleRate: Int) {
        self.mixer = mixer
        self.sampleRate = sampleRate
        super.init()
    }

    /// Start capturing system audio. Must be called from an async context.
    func start() async throws {
        // Get shareable content (displays, windows, apps)
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)

        guard let display = content.displays.first else {
            fputs("Error: No display found for audio capture\n", stderr)
            exit(1)
        }

        // Create a content filter for the display — captures all system audio
        let filter = SCContentFilter(display: display, excludingWindows: [])

        // Configure stream for audio-only capture
        let config = SCStreamConfiguration()
        config.capturesAudio = true
        config.sampleRate = sampleRate
        config.channelCount = 1
        // Minimize video capture (can't fully disable it, so use smallest possible)
        config.width = 2
        config.height = 2
        config.minimumFrameInterval = CMTime(value: 1, timescale: 1) // 1 fps minimum
        config.showsCursor = false

        let stream = SCStream(filter: filter, configuration: config, delegate: nil)
        self.stream = stream

        try stream.addStreamOutput(self, type: .audio, sampleHandlerQueue: captureQueue)
        try await stream.startCapture()

        fputs("SystemAudioCapture: Started capturing system audio\n", stderr)
    }

    func stop() async {
        guard let stream = stream else { return }
        do {
            try await stream.stopCapture()
            fputs("SystemAudioCapture: Stopped\n", stderr)
        } catch {
            fputs("SystemAudioCapture: Error stopping: \(error)\n", stderr)
        }
        self.stream = nil
    }

    // MARK: - SCStreamOutput

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio else { return }
        guard sampleBuffer.isValid else { return }

        // Extract Float32 PCM samples from the CMSampleBuffer
        guard let samples = extractFloat32Samples(from: sampleBuffer) else { return }
        mixer.feedSystem(samples)
    }

    // MARK: - Sample extraction

    private func extractFloat32Samples(from sampleBuffer: CMSampleBuffer) -> [Float]? {
        guard let blockBuffer = sampleBuffer.dataBuffer else { return nil }

        var length = 0
        var dataPointer: UnsafeMutablePointer<Int8>?

        let status = CMBlockBufferGetDataPointer(
            blockBuffer,
            atOffset: 0,
            lengthAtOffsetOut: nil,
            totalLengthOut: &length,
            dataPointerOut: &dataPointer
        )

        guard status == kCMBlockBufferNoErr, let ptr = dataPointer, length > 0 else {
            return nil
        }

        // Check the audio format to handle correctly
        guard let formatDesc = sampleBuffer.formatDescription else { return nil }
        let asbd = CMAudioFormatDescriptionGetStreamBasicDescription(formatDesc)?.pointee

        if let asbd = asbd {
            let bytesPerSample = Int(asbd.mBitsPerChannel / 8)
            let channels = Int(asbd.mChannelsPerFrame)

            if asbd.mFormatFlags & kAudioFormatFlagIsFloat != 0 && bytesPerSample == 4 {
                // Already Float32
                let floatCount = length / MemoryLayout<Float>.size
                let floatPtr = UnsafeRawPointer(ptr).bindMemory(to: Float.self, capacity: floatCount)

                if channels == 1 {
                    return Array(UnsafeBufferPointer(start: floatPtr, count: floatCount))
                } else {
                    // Downmix to mono by averaging channels
                    let frameCount = floatCount / channels
                    var mono = [Float](repeating: 0, count: frameCount)
                    for frame in 0..<frameCount {
                        var sum: Float = 0
                        for ch in 0..<channels {
                            sum += floatPtr[frame * channels + ch]
                        }
                        mono[frame] = sum / Float(channels)
                    }
                    return mono
                }
            } else if bytesPerSample == 2 {
                // Int16 — convert to Float32
                let int16Count = length / MemoryLayout<Int16>.size
                let int16Ptr = UnsafeRawPointer(ptr).bindMemory(to: Int16.self, capacity: int16Count)
                let frameCount = int16Count / channels
                var mono = [Float](repeating: 0, count: frameCount)
                for frame in 0..<frameCount {
                    var sum: Float = 0
                    for ch in 0..<channels {
                        sum += Float(int16Ptr[frame * channels + ch]) / 32768.0
                    }
                    mono[frame] = sum / Float(channels)
                }
                return mono
            }
        }

        // Fallback: assume Float32 mono
        let floatCount = length / MemoryLayout<Float>.size
        guard floatCount > 0 else { return nil }
        let floatPtr = UnsafeRawPointer(ptr).bindMemory(to: Float.self, capacity: floatCount)
        return Array(UnsafeBufferPointer(start: floatPtr, count: floatCount))
    }
}
