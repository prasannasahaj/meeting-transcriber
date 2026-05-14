import Foundation

/// Mixes system audio and mic audio into a single PCM stream written to stdout or a named pipe.
/// Uses dual ring buffers with lock-protected access and a background drain loop.
final class AudioMixer: @unchecked Sendable {
    private let lock = NSLock()
    private var systemBuffer: [Float] = []
    private var micBuffer: [Float] = []
    private var systemActive = false
    private var micActive = false
    private let startTime = Date()
    private let singleSourceTimeout: TimeInterval = 2.0

    private let outputHandle: FileHandle
    private var drainThread: Thread?
    private var running = true

    /// If pipePath is nil, writes to stdout. Otherwise creates/opens a named pipe.
    init(pipePath: String? = nil) {
        if let path = pipePath {
            // Create named pipe if it doesn't exist
            let fm = FileManager.default
            if !fm.fileExists(atPath: path) {
                mkfifo(path, 0o644)
            }
            guard let handle = FileHandle(forWritingAtPath: path) else {
                fputs("Error: Cannot open pipe at \(path)\n", stderr)
                exit(1)
            }
            self.outputHandle = handle
        } else {
            self.outputHandle = FileHandle.standardOutput
        }
    }

    func start() {
        let thread = Thread { [weak self] in
            self?.drainLoop()
        }
        thread.name = "AudioMixer-Drain"
        thread.qualityOfService = .userInteractive
        self.drainThread = thread
        thread.start()
    }

    func stop() {
        running = false
        // Flush remaining audio
        drainRemaining()
    }

    // MARK: - Feed methods (called from capture callbacks)

    func feedSystem(_ samples: [Float]) {
        lock.lock()
        systemBuffer.append(contentsOf: samples)
        systemActive = true
        lock.unlock()
    }

    func feedMic(_ samples: [Float]) {
        lock.lock()
        micBuffer.append(contentsOf: samples)
        micActive = true
        lock.unlock()
    }

    // MARK: - Drain loop

    private func drainLoop() {
        while running {
            Thread.sleep(forTimeInterval: 0.020) // 20ms interval
            drainOnce()
        }
    }

    private func drainOnce() {
        lock.lock()
        let elapsed = Date().timeIntervalSince(startTime)
        let sysCount = systemBuffer.count
        let micCount = micBuffer.count

        // Determine how many samples to drain
        let drainCount: Int
        var mode: DrainMode

        if sysCount > 0 && micCount > 0 {
            // Both sources have data — mix them
            drainCount = min(sysCount, micCount)
            mode = .mix
        } else if elapsed < singleSourceTimeout {
            // Still within timeout — wait for both sources
            lock.unlock()
            return
        } else if sysCount > 0 {
            // Only system audio available after timeout
            drainCount = sysCount
            mode = .systemOnly
        } else if micCount > 0 {
            // Only mic available after timeout
            drainCount = micCount
            mode = .micOnly
        } else {
            lock.unlock()
            return
        }

        // Extract samples
        let sysSamples: [Float]
        let micSamples: [Float]

        switch mode {
        case .mix:
            sysSamples = Array(systemBuffer.prefix(drainCount))
            micSamples = Array(micBuffer.prefix(drainCount))
            systemBuffer.removeFirst(drainCount)
            micBuffer.removeFirst(drainCount)
        case .systemOnly:
            sysSamples = Array(systemBuffer.prefix(drainCount))
            micSamples = []
            systemBuffer.removeFirst(drainCount)
        case .micOnly:
            sysSamples = []
            micSamples = Array(micBuffer.prefix(drainCount))
            micBuffer.removeFirst(drainCount)
        }
        lock.unlock()

        // Mix and write
        let mixed = mixSamples(system: sysSamples, mic: micSamples, mode: mode)
        writeSamples(mixed)
    }

    private func drainRemaining() {
        // Drain whatever is left in buffers
        lock.lock()
        let sysSamples = systemBuffer
        let micSamples = micBuffer
        systemBuffer.removeAll()
        micBuffer.removeAll()
        lock.unlock()

        if !sysSamples.isEmpty && !micSamples.isEmpty {
            let count = min(sysSamples.count, micSamples.count)
            let mixed = mixSamples(
                system: Array(sysSamples.prefix(count)),
                mic: Array(micSamples.prefix(count)),
                mode: .mix
            )
            writeSamples(mixed)
            // Write any remaining tail from the longer buffer
            if sysSamples.count > count {
                writeSamples(Array(sysSamples.dropFirst(count)))
            } else if micSamples.count > count {
                writeSamples(Array(micSamples.dropFirst(count)))
            }
        } else if !sysSamples.isEmpty {
            writeSamples(sysSamples)
        } else if !micSamples.isEmpty {
            writeSamples(micSamples)
        }
    }

    // MARK: - Mixing

    private enum DrainMode {
        case mix, systemOnly, micOnly
    }

    private func mixSamples(system: [Float], mic: [Float], mode: DrainMode) -> [Float] {
        switch mode {
        case .systemOnly:
            return system
        case .micOnly:
            return mic
        case .mix:
            // Scale each source by 0.5 before summing so two simultaneously
            // loud sources can't exceed ±1.0 and trigger hard-clip distortion.
            // This costs ~6 dB of headroom per source, but Whisper doesn't care
            // about absolute level — only relative SNR — and the alternative
            // (summing then clamping) produces audible crackle whenever both
            // speakers are loud at the same time.
            return zip(system, mic).map { s, m in
                (s + m) * 0.5
            }
        }
    }

    // MARK: - Output

    private func writeSamples(_ samples: [Float]) {
        guard !samples.isEmpty else { return }
        let data = samples.withUnsafeBufferPointer { buffer in
            Data(buffer: buffer)
        }
        do {
            try outputHandle.write(contentsOf: data)
        } catch {
            // Broken pipe — downstream process exited
            fputs("AudioMixer: Write error (broken pipe?), stopping.\n", stderr)
            running = false
        }
    }
}
