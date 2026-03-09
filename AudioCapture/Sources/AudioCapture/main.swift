import Foundation

let args = CLIArguments.parse()

// Handle --list-devices
if args.listDevices {
    MicCapture.listDevices()
    exit(0)
}

fputs("AudioCapture: sample_rate=\(args.sampleRate) output=\(args.outputMode.rawValue)\n", stderr)

// Set up the audio mixer
let pipePath: String? = args.outputMode == .pipe ? "/tmp/transcriber-audio.pipe" : nil
let mixer = AudioMixer(pipePath: pipePath)

// Set up capture objects
let systemCapture = SystemAudioCapture(mixer: mixer, sampleRate: args.sampleRate)
let micCapture = MicCapture(mixer: mixer, sampleRate: args.sampleRate)

// Track if we're shutting down to handle double Ctrl+C
var isShuttingDown = false

// SIGINT handler for graceful shutdown
let sigintSource = DispatchSource.makeSignalSource(signal: SIGINT, queue: .main)
signal(SIGINT, SIG_IGN) // Let DispatchSource handle it

sigintSource.setEventHandler {
    if isShuttingDown {
        fputs("\nForce exit.\n", stderr)
        exit(1)
    }
    isShuttingDown = true
    fputs("\nShutting down...\n", stderr)

    // Stop captures and mixer
    micCapture.stop()
    mixer.stop()

    Task {
        await systemCapture.stop()
        fputs("AudioCapture: Done.\n", stderr)
        exit(0)
    }
}
sigintSource.resume()

// Start everything in an async context (SCK requires it)
Task {
    // Start system audio capture
    do {
        try await systemCapture.start()
    } catch {
        let msg = "\(error)"
        if msg.contains("permission") || msg.contains("TCCDeny") || msg.contains("denied") {
            fputs("""
            Error: Screen Recording permission denied.

            To fix: System Settings → Privacy & Security → Screen Recording
            Add your terminal app (Terminal, iTerm, etc.) and restart it.

            """, stderr)
        } else {
            fputs("Error starting system audio capture: \(error)\n", stderr)
            fputs("Continuing with mic-only capture...\n", stderr)
        }
    }

    // Start mic capture
    do {
        try micCapture.start(deviceName: args.micDevice)
    } catch {
        fputs("Warning: Mic capture failed: \(error)\n", stderr)
        fputs("Continuing with system audio only...\n", stderr)
    }

    // Start the mixer drain loop
    mixer.start()

    fputs("AudioCapture: Running. Press Ctrl+C to stop.\n", stderr)
}

// Keep the process alive
dispatchMain()
