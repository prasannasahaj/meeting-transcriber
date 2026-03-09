import Foundation
import AVFoundation
import CoreAudio

/// Captures microphone audio using AVAudioEngine, resampling to the target format.
final class MicCapture: @unchecked Sendable {
    private let engine = AVAudioEngine()
    private let mixer: AudioMixer
    private let sampleRate: Int
    private var converter: AVAudioConverter?

    init(mixer: AudioMixer, sampleRate: Int) {
        self.mixer = mixer
        self.sampleRate = sampleRate
    }

    /// List available audio input devices.
    static func listDevices() {
        var propertyAddress = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDevices,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )

        var dataSize: UInt32 = 0
        var status = AudioObjectGetPropertyDataSize(
            AudioObjectID(kAudioObjectSystemObject),
            &propertyAddress,
            0, nil,
            &dataSize
        )
        guard status == noErr else {
            fputs("Error listing audio devices\n", stderr)
            return
        }

        let deviceCount = Int(dataSize) / MemoryLayout<AudioDeviceID>.size
        var devices = [AudioDeviceID](repeating: 0, count: deviceCount)

        status = AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject),
            &propertyAddress,
            0, nil,
            &dataSize,
            &devices
        )
        guard status == noErr else { return }

        fputs("Available input devices:\n", stderr)
        for device in devices {
            // Check if device has input channels
            var inputAddress = AudioObjectPropertyAddress(
                mSelector: kAudioDevicePropertyStreamConfiguration,
                mScope: kAudioDevicePropertyScopeInput,
                mElement: kAudioObjectPropertyElementMain
            )

            var bufferSize: UInt32 = 0
            guard AudioObjectGetPropertyDataSize(device, &inputAddress, 0, nil, &bufferSize) == noErr else {
                continue
            }

            let bufferList = UnsafeMutablePointer<AudioBufferList>.allocate(capacity: Int(bufferSize))
            defer { bufferList.deallocate() }

            guard AudioObjectGetPropertyData(device, &inputAddress, 0, nil, &bufferSize, bufferList) == noErr else {
                continue
            }

            let inputChannels = UnsafeMutableAudioBufferListPointer(bufferList).reduce(0) { $0 + Int($1.mNumberChannels) }
            guard inputChannels > 0 else { continue }

            // Get device name
            var nameAddress = AudioObjectPropertyAddress(
                mSelector: kAudioDevicePropertyDeviceNameCFString,
                mScope: kAudioObjectPropertyScopeGlobal,
                mElement: kAudioObjectPropertyElementMain
            )
            var nameSize = UInt32(MemoryLayout<Unmanaged<CFString>>.size)
            var nameRef: Unmanaged<CFString>?
            if AudioObjectGetPropertyData(device, &nameAddress, 0, nil, &nameSize, &nameRef) == noErr,
               let name = nameRef?.takeUnretainedValue() {
                fputs("  - \(name) (\(inputChannels) ch)\n", stderr)
            }
        }
    }

    /// Select a specific input device by name.
    private func selectDevice(named name: String) -> AudioDeviceID? {
        var propertyAddress = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDevices,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )

        var dataSize: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(
            AudioObjectID(kAudioObjectSystemObject),
            &propertyAddress, 0, nil, &dataSize
        ) == noErr else { return nil }

        let deviceCount = Int(dataSize) / MemoryLayout<AudioDeviceID>.size
        var devices = [AudioDeviceID](repeating: 0, count: deviceCount)
        guard AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject),
            &propertyAddress, 0, nil, &dataSize, &devices
        ) == noErr else { return nil }

        for device in devices {
            var nameAddress = AudioObjectPropertyAddress(
                mSelector: kAudioDevicePropertyDeviceNameCFString,
                mScope: kAudioObjectPropertyScopeGlobal,
                mElement: kAudioObjectPropertyElementMain
            )
            var nameSize = UInt32(MemoryLayout<Unmanaged<CFString>>.size)
            var nameRef: Unmanaged<CFString>?
            if AudioObjectGetPropertyData(device, &nameAddress, 0, nil, &nameSize, &nameRef) == noErr,
               let deviceName = nameRef?.takeUnretainedValue() {
                if (deviceName as String).localizedCaseInsensitiveContains(name) {
                    return device
                }
            }
        }
        return nil
    }

    func start(deviceName: String? = nil) throws {
        // Set specific input device if requested
        if let name = deviceName {
            guard let deviceID = selectDevice(named: name) else {
                fputs("Error: Mic device '\(name)' not found. Available devices:\n", stderr)
                MicCapture.listDevices()
                exit(1)
            }

            var deviceIDVar = deviceID
            var address = AudioObjectPropertyAddress(
                mSelector: kAudioHardwarePropertyDefaultInputDevice,
                mScope: kAudioObjectPropertyScopeGlobal,
                mElement: kAudioObjectPropertyElementMain
            )
            AudioObjectSetPropertyData(
                AudioObjectID(kAudioObjectSystemObject),
                &address,
                0, nil,
                UInt32(MemoryLayout<AudioDeviceID>.size),
                &deviceIDVar
            )
        }

        let inputNode = engine.inputNode
        let nativeFormat = inputNode.outputFormat(forBus: 0)

        fputs("MicCapture: Native format: \(nativeFormat.sampleRate)Hz, \(nativeFormat.channelCount)ch\n", stderr)

        // Target format: Float32, mono, target sample rate
        guard let targetFormat = AVAudioFormat(
            commonFormat: .pcmFormatFloat32,
            sampleRate: Double(sampleRate),
            channels: 1,
            interleaved: false
        ) else {
            fputs("Error: Cannot create target audio format\n", stderr)
            return
        }

        // Create converter if resampling is needed
        if nativeFormat.sampleRate != Double(sampleRate) || nativeFormat.channelCount != 1 {
            converter = AVAudioConverter(from: nativeFormat, to: targetFormat)
            if converter == nil {
                fputs("Warning: Cannot create audio converter, mic audio may have wrong format\n", stderr)
            }
        }

        let bufferSize: AVAudioFrameCount = 1024
        inputNode.installTap(onBus: 0, bufferSize: bufferSize, format: nativeFormat) { [weak self] buffer, _ in
            self?.processMicBuffer(buffer)
        }

        engine.prepare()
        try engine.start()

        fputs("MicCapture: Started\n", stderr)
    }

    func stop() {
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        fputs("MicCapture: Stopped\n", stderr)
    }

    private func processMicBuffer(_ buffer: AVAudioPCMBuffer) {
        if let converter = converter {
            // Need to resample/convert
            let ratio = Double(sampleRate) / buffer.format.sampleRate
            let outputFrameCount = AVAudioFrameCount(Double(buffer.frameLength) * ratio)
            guard let outputBuffer = AVAudioPCMBuffer(
                pcmFormat: converter.outputFormat,
                frameCapacity: outputFrameCount
            ) else { return }

            var error: NSError?
            var inputConsumed = false
            converter.convert(to: outputBuffer, error: &error) { _, outStatus in
                if inputConsumed {
                    outStatus.pointee = .noDataNow
                    return nil
                }
                inputConsumed = true
                outStatus.pointee = .haveData
                return buffer
            }

            if let error = error {
                fputs("MicCapture: Conversion error: \(error)\n", stderr)
                return
            }

            if let channelData = outputBuffer.floatChannelData {
                let samples = Array(UnsafeBufferPointer(
                    start: channelData[0],
                    count: Int(outputBuffer.frameLength)
                ))
                mixer.feedMic(samples)
            }
        } else {
            // No conversion needed — already in target format
            if let channelData = buffer.floatChannelData {
                let samples = Array(UnsafeBufferPointer(
                    start: channelData[0],
                    count: Int(buffer.frameLength)
                ))
                mixer.feedMic(samples)
            }
        }
    }
}
