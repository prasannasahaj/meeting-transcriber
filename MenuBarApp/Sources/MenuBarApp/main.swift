import SwiftUI
import AppKit

// MARK: - App entry

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        // No Dock icon, no application menu — pure menu-bar utility.
        NSApp.setActivationPolicy(.accessory)
    }
}

@main
struct MeetingTranscriberApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var controller = RecordingController()

    var body: some Scene {
        MenuBarExtra {
            MenuContent(controller: controller)
        } label: {
            MenuBarLabel(controller: controller)
        }
        .menuBarExtraStyle(.window)
    }
}

// MARK: - Menu bar label (icon + optional elapsed time)

struct MenuBarLabel: View {
    @ObservedObject var controller: RecordingController

    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: controller.state == .recording
                  ? "record.circle.fill"
                  : "mic.fill")
                .foregroundStyle(controller.state == .recording ? .red : .primary)
            if controller.state == .recording {
                Text(controller.elapsedString)
                    .font(.system(.caption, design: .monospaced))
            }
        }
    }
}

// MARK: - Dropdown contents

struct MenuContent: View {
    @ObservedObject var controller: RecordingController
    @State private var meetingName: String = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            // ---- Title ----
            Text("Meeting Transcriber")
                .font(.headline)

            Divider()

            // ---- Meeting name field ----
            if controller.state == .idle {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Meeting name").font(.caption).foregroundStyle(.secondary)
                    TextField(controller.defaultMeetingName, text: $meetingName)
                        .textFieldStyle(.roundedBorder)
                }
            } else {
                Text("Recording: \(controller.activeMeetingName)")
                    .font(.subheadline)
                Text(controller.statusLine)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                    .frame(maxWidth: 260, alignment: .leading)
            }

            // ---- Start/Stop button ----
            HStack {
                Spacer()
                if controller.state == .idle {
                    Button(action: {
                        let name = meetingName.trimmingCharacters(in: .whitespaces)
                        controller.start(meetingName: name.isEmpty ? nil : name)
                        meetingName = ""
                    }) {
                        Label("Start recording", systemImage: "record.circle")
                    }
                    .keyboardShortcut(.return, modifiers: [])
                } else {
                    Button(role: .destructive, action: { controller.stop() }) {
                        Label("Stop and save", systemImage: "stop.circle.fill")
                    }
                    .keyboardShortcut(.return, modifiers: [])
                }
                Spacer()
            }

            Divider()

            // ---- Recent transcripts ----
            Text("Recent transcripts").font(.caption).foregroundStyle(.secondary)
            if controller.recentTranscripts.isEmpty {
                Text("No transcripts yet")
                    .font(.caption)
                    .foregroundStyle(.tertiary)
            } else {
                ForEach(controller.recentTranscripts, id: \.path) { entry in
                    Button(action: { entry.open() }) {
                        HStack {
                            Image(systemName: "doc.text")
                            VStack(alignment: .leading, spacing: 1) {
                                Text(entry.name).font(.system(size: 12))
                                Text(entry.relativeDate)
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                        }
                    }
                    .buttonStyle(.plain)
                }
            }

            Divider()

            // ---- Quit ----
            HStack {
                Spacer()
                Button("Quit") { NSApp.terminate(nil) }
                    .keyboardShortcut("q")
            }
        }
        .padding(12)
        .frame(width: 300)
        .onAppear { controller.refreshRecent() }
    }
}

// MARK: - Recording controller

enum RecordingState {
    case idle
    case recording
}

@MainActor
final class RecordingController: ObservableObject {
    @Published var state: RecordingState = .idle
    @Published var statusLine: String = ""
    @Published var elapsedString: String = "00:00:00"
    @Published var recentTranscripts: [TranscriptEntry] = []
    @Published var activeMeetingName: String = ""

    private var process: Process?
    private var stderrPipe: Pipe?
    private var startedAt: Date?
    private var elapsedTimer: Timer?

    // Path constants — resolved in this order:
    //   1. $MEETING_TRANSCRIBER_ROOT environment variable (highest priority)
    //   2. `MeetingTranscriberRepoRoot` key in the .app's Info.plist
    //   3. Walk up from the executable (works for `swift build` runs from MenuBarApp/.build)
    private let repoRoot: URL = {
        if let envPath = ProcessInfo.processInfo.environment["MEETING_TRANSCRIBER_ROOT"] {
            return URL(fileURLWithPath: envPath)
        }
        if let plistPath = Bundle.main.object(forInfoDictionaryKey: "MeetingTranscriberRepoRoot") as? String,
           !plistPath.isEmpty {
            return URL(fileURLWithPath: plistPath)
        }
        let exe = Bundle.main.bundleURL
        return exe
            .deletingLastPathComponent()  // release/
            .deletingLastPathComponent()  // .build/
            .deletingLastPathComponent()  // MenuBarApp/
            .deletingLastPathComponent()  // repo root
    }()

    private var runScript: URL { repoRoot.appendingPathComponent("run.sh") }
    private var transcriptsDir: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Documents/Transcripts")
    }

    var defaultMeetingName: String {
        let df = DateFormatter()
        // en_US_POSIX is required when hardcoding a format string — otherwise
        // the user's locale (12-hour clock setting) can leak in and append
        // "am"/"pm" to "HHmmss" outputs.
        df.locale = Locale(identifier: "en_US_POSIX")
        df.dateFormat = "yyyyMMdd-HHmmss"
        return "meeting-\(df.string(from: Date()))"
    }

    // ---- Start ----

    func start(meetingName: String? = nil) {
        guard state == .idle else { return }

        guard FileManager.default.fileExists(atPath: runScript.path) else {
            statusLine = "run.sh not found at \(runScript.path) — set MEETING_TRANSCRIBER_ROOT or rebuild the .app with build_app.sh"
            return
        }

        let name = meetingName ?? defaultMeetingName
        activeMeetingName = name

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/bin/bash")
        proc.arguments = [runScript.path, name]
        proc.currentDirectoryURL = repoRoot

        // We need PATH to include uv, ffmpeg etc. Pull from the user's login shell.
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = (env["PATH"] ?? "") + ":/opt/homebrew/bin:/usr/local/bin"

        // Point run.sh at the AudioCapture binary that's bundled INSIDE this .app.
        // macOS attributes Screen Recording + Microphone permission requests to
        // the binary that calls into ScreenCaptureKit / AVAudioEngine. Using the
        // bundled copy keeps that binary inside the parent .app's signed
        // boundary, so permissions are granted to "MeetingTranscriber" instead
        // of a free-standing "AudioCapture" entry in System Settings.
        let bundledAudioCapture = Bundle.main.bundleURL
            .appendingPathComponent("Contents/Resources/AudioCapture")
        if FileManager.default.isExecutableFile(atPath: bundledAudioCapture.path) {
            env["AUDIO_CAPTURE_BIN"] = bundledAudioCapture.path
        }
        proc.environment = env

        let pipe = Pipe()
        proc.standardError = pipe
        proc.standardOutput = FileHandle.nullDevice  // run.sh prints transcript to stdout; we don't need it in the app

        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty, let line = String(data: data, encoding: .utf8) else { return }
            // Take the last non-empty line as the current status.
            let trimmed = line.split(whereSeparator: \.isNewline).last.map(String.init)
            if let trimmed, !trimmed.isEmpty {
                Task { @MainActor [weak self] in
                    self?.statusLine = trimmed
                }
            }
        }

        proc.terminationHandler = { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.handleProcessExit()
            }
        }

        do {
            try proc.run()
        } catch {
            statusLine = "Failed to start: \(error.localizedDescription)"
            return
        }

        process = proc
        stderrPipe = pipe
        startedAt = Date()
        state = .recording
        statusLine = "Starting…"

        // Tick elapsed every second.
        elapsedTimer?.invalidate()
        elapsedTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.tickElapsed()
            }
        }
    }

    // ---- Stop ----

    func stop() {
        guard state == .recording, let proc = process else { return }
        let rootPid = proc.processIdentifier

        // Signal only AudioCapture (the live audio source). It exits, its stdout
        // pipe closes, Python sees EOF, finishes its final flush, and run.sh
        // proceeds naturally to cleanup_transcript + claude summary. Signalling
        // every descendant would kill those post-processing steps too, leaving
        // only the raw transcript on disk.
        let allDescendants = descendantPIDs(of: rootPid)
        let audioCapturePids = Self.pidsMatching(allDescendants) { name in
            name.contains("AudioCapture")
        }

        if audioCapturePids.isEmpty {
            // Fallback: signal the whole tree if we can't find AudioCapture.
            for pid in [rootPid] + allDescendants { kill(pid, SIGINT) }
        } else {
            for pid in audioCapturePids { kill(pid, SIGINT) }
        }
        statusLine = "Stopping… (running cleanup + summary)"

        // Safety net: if the pipeline hasn't exited within 5 minutes, hard-kill.
        // The summary step (claude -p) can take a while, so give it real time.
        DispatchQueue.global().asyncAfter(deadline: .now() + 300) { [weak self] in
            guard let self else { return }
            Task { @MainActor in
                guard self.state == .recording, let p = self.process else { return }
                let stragglers = [p.processIdentifier] + Self.descendantPIDs(of: p.processIdentifier)
                for pid in stragglers { kill(pid, SIGKILL) }
                self.statusLine = "Force-stopped after timeout."
            }
        }
    }

    /// Filter a list of PIDs to those whose process name matches a predicate.
    private static func pidsMatching(_ pids: [pid_t], where match: (String) -> Bool) -> [pid_t] {
        guard !pids.isEmpty else { return [] }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/ps")
        p.arguments = ["-o", "pid=,comm=", "-p", pids.map(String.init).joined(separator: ",")]
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        do { try p.run() } catch { return [] }
        p.waitUntilExit()
        let data = out.fileHandleForReading.readDataToEndOfFile()
        guard let s = String(data: data, encoding: .utf8) else { return [] }
        var result: [pid_t] = []
        for line in s.split(whereSeparator: \.isNewline) {
            let parts = line.split(separator: " ", maxSplits: 1, omittingEmptySubsequences: true)
            guard parts.count == 2, let pid = pid_t(parts[0].trimmingCharacters(in: .whitespaces)) else { continue }
            let name = String(parts[1])
            if match(name) { result.append(pid) }
        }
        return result
    }

    /// Return every transitive descendant PID of `root` (parent first, then deeper).
    /// Uses `pgrep -P` to walk the tree without depending on /proc.
    static func descendantPIDs(of root: pid_t) -> [pid_t] {
        var result: [pid_t] = []
        var frontier: [pid_t] = [root]
        while let parent = frontier.popLast() {
            let kids = childrenOf(parent)
            result.append(contentsOf: kids)
            frontier.append(contentsOf: kids)
        }
        return result
    }

    private static func childrenOf(_ parent: pid_t) -> [pid_t] {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/pgrep")
        p.arguments = ["-P", String(parent)]
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        do { try p.run() } catch { return [] }
        p.waitUntilExit()
        let data = out.fileHandleForReading.readDataToEndOfFile()
        guard let s = String(data: data, encoding: .utf8) else { return [] }
        return s.split(whereSeparator: \.isNewline)
            .compactMap { pid_t($0.trimmingCharacters(in: .whitespaces)) }
    }

    /// Instance shim so `stop()` can use the static helper without the type prefix.
    private func descendantPIDs(of root: pid_t) -> [pid_t] {
        Self.descendantPIDs(of: root)
    }

    private func handleProcessExit() {
        stderrPipe?.fileHandleForReading.readabilityHandler = nil
        process = nil
        stderrPipe = nil
        startedAt = nil
        elapsedTimer?.invalidate()
        elapsedTimer = nil
        state = .idle
        elapsedString = "00:00:00"
        statusLine = ""
        refreshRecent()
    }

    private func tickElapsed() {
        guard let startedAt else { return }
        let elapsed = Int(Date().timeIntervalSince(startedAt))
        let h = elapsed / 3600
        let m = (elapsed % 3600) / 60
        let s = elapsed % 60
        elapsedString = String(format: "%02d:%02d:%02d", h, m, s)
    }

    // ---- Recent transcripts ----

    func refreshRecent() {
        let fm = FileManager.default
        guard let entries = try? fm.contentsOfDirectory(
            at: transcriptsDir,
            includingPropertiesForKeys: [.contentModificationDateKey, .isDirectoryKey],
            options: [.skipsHiddenFiles]
        ) else {
            recentTranscripts = []
            return
        }

        let dirs = entries.compactMap { url -> (URL, Date)? in
            let vals = try? url.resourceValues(forKeys: [.isDirectoryKey, .contentModificationDateKey])
            guard vals?.isDirectory == true, let mtime = vals?.contentModificationDate else { return nil }
            return (url, mtime)
        }

        let sorted = dirs.sorted { $0.1 > $1.1 }.prefix(5)
        recentTranscripts = sorted.compactMap { (dir, mtime) -> TranscriptEntry? in
            let cleaned = dir.appendingPathComponent("transcript_clean.md")
            let raw = dir.appendingPathComponent("transcript.md")
            let target: URL
            if fm.fileExists(atPath: cleaned.path) {
                target = cleaned
            } else if fm.fileExists(atPath: raw.path) {
                target = raw
            } else {
                return nil
            }
            return TranscriptEntry(name: dir.lastPathComponent, path: target, modified: mtime)
        }
    }
}

// MARK: - Transcript entry model

struct TranscriptEntry {
    let name: String
    let path: URL
    let modified: Date

    var relativeDate: String {
        let fmt = RelativeDateTimeFormatter()
        fmt.unitsStyle = .short
        return fmt.localizedString(for: modified, relativeTo: Date())
    }

    func open() {
        NSWorkspace.shared.open(path)
    }
}
