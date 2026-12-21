import AppKit
import CryptoKit
import Observation

@MainActor @Observable
final class VirtualViewerRuntime {
    static let browserURL = URL(string: "http://127.0.0.1:18767/")!
    static let agentURL = URL(string: "http://127.0.0.1:18768/")!

    private let root = Bundle.main.bundleURL.deletingLastPathComponent()
    private var process: Process?
    var isReady = false
    var isStarting = false
    var errorMessage = ""
    var browsingServer = false

    private func workspaceURL(embedded: Bool) -> URL {
        var components = URLComponents(url: Self.browserURL, resolvingAgainstBaseURL: false)!
        var items: [URLQueryItem] = []
        if embedded { items.append(URLQueryItem(name: "embedded", value: "1")) }
        if browsingServer { items.append(URLQueryItem(name: "storage", value: "server")) }
        components.queryItems = items.isEmpty ? nil : items
        return components.url!
    }

    var embeddedURL: URL { workspaceURL(embedded: true) }

    func didNavigate(to url: URL) {
        guard url.scheme == Self.browserURL.scheme, url.host == Self.browserURL.host,
              url.port == Self.browserURL.port else { return }
        browsingServer = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?
            .contains(where: { $0.name == "storage" && $0.value == "server" }) == true
    }

    private var dataDirectory: URL {
        root.appendingPathComponent("virtual-viewer/data", isDirectory: true)
    }

    private var workspaceID: String {
        let path = dataDirectory.resolvingSymlinksInPath().standardizedFileURL.path
        return SHA256.hash(data: Data(path.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    private struct Health: Decodable {
        let application: String
        let status: String
        let hardware_control: Bool
        let storage_location: String
        let workspace_id: String
    }

    private func health(_ url: URL) async -> Health? {
        let config = URLSessionConfiguration.ephemeral
        config.connectionProxyDictionary = [:]
        let session = URLSession(configuration: config)
        defer { session.finishTasksAndInvalidate() }
        let request = URLRequest(url: url.appendingPathComponent("api/health"),
                                 cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 2)
        guard let (data, response) = try? await session.data(for: request),
              (response as? HTTPURLResponse)?.statusCode == 200 else { return nil }
        return try? JSONDecoder().decode(Health.self, from: data)
    }

    private func compatible(_ health: Health) -> Bool {
        health.application == "microworld_virtual_viewer" && health.status == "ready" &&
        !health.hardware_control && health.storage_location == "local" && health.workspace_id == workspaceID
    }

    private func serviceIsReady() async throws -> Bool {
        guard let browser = await health(Self.browserURL) else { return false }
        guard compatible(browser) else {
            throw RuntimeError.message("Another virtual viewer is using port 18767. Close that viewer and try again.")
        }
        guard let agent = await health(Self.agentURL), compatible(agent) else {
            throw RuntimeError.message("The virtual viewer's restricted agent service is unavailable on port 18768.")
        }
        return true
    }

    func start() async {
        guard !isStarting else { return }
        isStarting = true
        errorMessage = ""
        defer { isStarting = false }
        do {
            try FileManager.default.createDirectory(at: dataDirectory, withIntermediateDirectories: true)
            configureAgentProject()
            if try await serviceIsReady() {
                isReady = true
                return
            }
            isReady = false
            if process?.isRunning == true {
                for _ in 0..<8 {
                    if try await serviceIsReady() {
                        isReady = true
                        return
                    }
                    try await Task.sleep(for: .milliseconds(250))
                }
                throw RuntimeError.message("The virtual viewer stopped responding. Try again to restart it.")
            }
            let resources = Bundle.main.resourceURL!
            let entry = resources.appendingPathComponent("VirtualViewer/virtual-viewer/bundled_entry.py")
            guard FileManager.default.fileExists(atPath: entry.path) else {
                throw RuntimeError.message("The virtual viewer is missing from this MicroWorld build. Rebuild the application.")
            }
            let logs = root.appendingPathComponent("Logs", isDirectory: true)
            try FileManager.default.createDirectory(at: logs, withIntermediateDirectories: true)
            let logURL = logs.appendingPathComponent("virtual-viewer.log")
            FileManager.default.createFile(atPath: logURL.path, contents: nil)
            let output = try FileHandle(forWritingTo: logURL)
            defer { try? output.close() }
            try output.truncate(atOffset: 0)

            let next = Process()
            next.executableURL = resources.appendingPathComponent("Python/bin/python3")
            next.arguments = ["-E", "-s", "-B", entry.path,
                              "--data-dir", dataDirectory.path, "serve", "--port", "18767"]
            next.currentDirectoryURL = root
            var environment = ProcessInfo.processInfo.environment
            environment.removeValue(forKey: "MICROWORLD_VIRTUAL_CONFIG")
            next.environment = environment
            next.standardOutput = output
            next.standardError = output
            try next.run()
            process = next

            for _ in 0..<40 {
                if !next.isRunning { break }
                if try await serviceIsReady() {
                    isReady = true
                    return
                }
                try await Task.sleep(for: .milliseconds(250))
            }
            let detail = (try? String(contentsOf: logURL, encoding: .utf8))?.split(separator: "\n").last
            throw RuntimeError.message(detail.map(String.init) ?? "The virtual viewer did not start.")
        } catch {
            terminate()
            isReady = false
            errorMessage = error.localizedDescription
        }
    }

    private func configureAgentProject() {
        let resources = Bundle.main.resourceURL!
        let command = Process()
        command.executableURL = resources.appendingPathComponent("Python/bin/python3")
        command.arguments = ["-E", "-s", "-B", resources.appendingPathComponent("Runtime/virtual_agent.py").path,
                             root.path, "configure"]
        command.standardOutput = FileHandle.nullDevice
        command.standardError = FileHandle.nullDevice
        try? command.run()
    }

    func openCodex() {
        guard isReady else { return }
        let launcher = browsingServer ? "Open GPU Codex.command" : "Open Virtual Codex.command"
        NSWorkspace.shared.open(root.appendingPathComponent(launcher))
    }

    func openInBrowser() {
        NSWorkspace.shared.open(workspaceURL(embedded: false))
    }

    func openWorkspace() {
        if browsingServer { openInBrowser() }
        else { NSWorkspace.shared.open(dataDirectory) }
    }

    func terminate() {
        if process?.isRunning == true { process?.terminate() }
        process = nil
    }
}
