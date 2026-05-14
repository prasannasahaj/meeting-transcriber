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
        // SIGINT triggers the graceful shutdown path in transcriber.py (same as Ctrl+C).
        kill(proc.processIdentifier, SIGINT)
        statusLine = "Stopping… (running cleanup + summary)"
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
