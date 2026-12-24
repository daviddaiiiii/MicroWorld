import AppKit
import SwiftUI
import WebKit

struct VirtualWorkspaceView: View {
    let runtime: VirtualViewerRuntime

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 9) {
                Text("Virtual Slides").font(.title2.weight(.semibold))
                    .accessibilityAddTraits(.isHeader)
                Spacer()
                Label(runtime.browsingServer ? "GPU server workspace" : "Local workspace",
                      systemImage: runtime.browsingServer ? "server.rack" : "internaldrive")
                    .font(.caption)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .background(.primary.opacity(0.06), in: Capsule())
                Button("Open Codex", systemImage: "terminal", action: runtime.openCodex)
                    .disabled(!runtime.isReady)
                    .help("Open a pathology agent for the selected slide storage")
                Button("Open in Browser", systemImage: "arrow.up.right.square", action: runtime.openInBrowser)
                    .disabled(!runtime.isReady)
                    .help("Open the active virtual slide workspace in your browser")
            }
            .padding(.horizontal, 18)
            .frame(height: 53)
            Divider()
            if runtime.isReady {
                VirtualSlideWebView(url: runtime.embeddedURL, onNavigate: runtime.didNavigate)
                    .accessibilityIdentifier("virtual-slide-viewer")
            } else {
                VStack(spacing: 12) {
                    if runtime.isStarting {
                        ProgressView()
                        Text("Starting virtual viewer…").foregroundStyle(.secondary)
                    } else if !runtime.errorMessage.isEmpty {
                        Image(systemName: "exclamationmark.triangle")
                            .font(.title)
                            .foregroundStyle(.secondary)
                        Text(runtime.errorMessage).multilineTextAlignment(.center)
                        Button("Try Again") { Task { await runtime.start() } }
                            .buttonStyle(.borderedProminent)
                    }
                }
                .padding(24)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .background(Color(nsColor: .windowBackgroundColor))
    }
}

private struct VirtualSlideWebView: NSViewRepresentable {
    let url: URL
    let onNavigate: (URL) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(onNavigate: onNavigate) }

    func makeNSView(context: Context) -> WKWebView {
        let view = WKWebView()
        view.uiDelegate = context.coordinator
        view.navigationDelegate = context.coordinator
        view.load(URLRequest(url: url))
        return view
    }

    func updateNSView(_ view: WKWebView, context: Context) {}

    final class Coordinator: NSObject, WKUIDelegate, WKNavigationDelegate {
        let onNavigate: (URL) -> Void

        init(onNavigate: @escaping (URL) -> Void) {
            self.onNavigate = onNavigate
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            if let url = webView.url { onNavigate(url) }
        }

        func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                     initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
            let panel = NSOpenPanel()
            panel.canChooseFiles = true
            panel.canChooseDirectories = parameters.allowsDirectories
            panel.allowsMultipleSelection = parameters.allowsMultipleSelection
            panel.begin { response in
                completionHandler(response == .OK ? panel.urls : nil)
            }
        }

        func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                     for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            if let target = navigationAction.request.url, ["http", "https"].contains(target.scheme ?? "") {
                NSWorkspace.shared.open(target)
            }
            return nil
        }
    }
}
