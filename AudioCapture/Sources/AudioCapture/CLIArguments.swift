import Foundation

enum OutputMode: String {
    case stdout
    case pipe
}

struct CLIArguments {
    var sampleRate: Int = 16000
    var outputMode: OutputMode = .stdout
    var listDevices: Bool = false
    var micDevice: String? = nil

    static func parse() -> CLIArguments {
        var args = CLIArguments()
        let arguments = CommandLine.arguments
        var i = 1

        while i < arguments.count {
            switch arguments[i] {
            case "--sample-rate":
                i += 1
                guard i < arguments.count, let rate = Int(arguments[i]) else {
                    fputs("Error: --sample-rate requires an integer value\n", stderr)
                    exit(1)
                }
                args.sampleRate = rate

            case "--output":
                i += 1
                guard i < arguments.count, let mode = OutputMode(rawValue: arguments[i]) else {
                    fputs("Error: --output requires 'stdout' or 'pipe'\n", stderr)
                    exit(1)
                }
                args.outputMode = mode

            case "--list-devices":
                args.listDevices = true

            case "--mic-device":
                i += 1
                guard i < arguments.count else {
                    fputs("Error: --mic-device requires a device name\n", stderr)
                    exit(1)
                }
                args.micDevice = arguments[i]

            case "--help", "-h":
                printUsage()
                exit(0)

            default:
                fputs("Unknown option: \(arguments[i])\n", stderr)
                printUsage()
                exit(1)
            }
            i += 1
        }
        return args
    }

    static func printUsage() {
        let usage = """
        Usage: AudioCapture [options]

        Options:
          --sample-rate <rate>    Sample rate in Hz (default: 16000)
          --output <mode>         Output mode: stdout or pipe (default: stdout)
          --list-devices          List available audio input devices
          --mic-device <name>     Select specific mic device by name
          --help, -h              Show this help message
        """
        fputs(usage + "\n", stderr)
    }
}
