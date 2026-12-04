// Share to Project Athena from other apps (docs/PLAN-mobile.md, stage 6).
//
// The extension only keeps what was shared: it copies the files and the text into the App Group's
// inbox, one folder per share (`<milliseconds>-<random>/`, the files, then `share.json` last), and
// opens the app with projectathena://share. The app shows the sheet that asks where it goes
// (src/share.rs, static/js/phone/share.js). Nothing leaves the phone here.

import UIKit
import UniformTypeIdentifiers

private let appGroup = "group.app.athenalite.mobile"
private let inboxName = "share-inbox"
private let manifestName = "share.json"
private let maxFiles = 10

@objc(ShareViewController)
final class ShareViewController: UIViewController {
    private let label = UILabel()
    private var started = false

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        label.text = "Adding to Project Athena..."
        label.font = .preferredFont(forTextStyle: .body)
        label.textColor = .secondaryLabel
        label.numberOfLines = 0
        label.textAlignment = .center
        label.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(label)
        NSLayoutConstraint.activate([
            label.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            label.centerYAnchor.constraint(equalTo: view.centerYAnchor),
            label.leadingAnchor.constraint(greaterThanOrEqualTo: view.leadingAnchor, constant: 24),
            label.trailingAnchor.constraint(lessThanOrEqualTo: view.trailingAnchor, constant: -24),
        ])
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        guard !started else { return }
        started = true
        Task { await keep() }
    }

    @MainActor
    private func keep() async {
        guard let root = FileManager.default
            .containerURL(forSecurityApplicationGroupIdentifier: appGroup)?
            .appendingPathComponent(inboxName, isDirectory: true)
        else {
            return fail("Project Athena could not keep this. Open the app once, then share again.")
        }
        let id = "\(Int64(Date().timeIntervalSince1970 * 1000))-\(UUID().uuidString.prefix(8).lowercased())"
        let folder = root.appendingPathComponent(id, isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        } catch {
            return fail("Project Athena could not keep this. Try again.")
        }

        var texts: [String] = []
        var files: [[String: String]] = []
        let providers = (extensionContext?.inputItems as? [NSExtensionItem] ?? []).flatMap { $0.attachments ?? [] }
        for provider in providers {
            if let link = await webLink(provider) {
                texts.append(link)
            } else if let text = await plainText(provider) {
                texts.append(text)
            } else if files.count < maxFiles, let item = await copyFile(provider, into: folder, index: files.count) {
                files.append(item)
            }
        }

        let text = texts.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
        guard !text.isEmpty || !files.isEmpty else {
            try? FileManager.default.removeItem(at: folder)
            return fail("There was nothing here Project Athena can keep.")
        }
        let manifest: [String: Any] = ["text": unique(text).joined(separator: "\n\n"), "files": files]
        guard let data = try? JSONSerialization.data(withJSONObject: manifest),
              (try? data.write(to: folder.appendingPathComponent(manifestName), options: .atomic)) != nil
        else {
            try? FileManager.default.removeItem(at: folder)
            return fail("Project Athena could not keep this. Try again.")
        }

        if openApp() {
            extensionContext?.completeRequest(returningItems: nil)
        } else {
            label.text = "Saved. Open Project Athena to choose where it goes."
            try? await Task.sleep(nanoseconds: 1_600_000_000)
            extensionContext?.completeRequest(returningItems: nil)
        }
    }

    @MainActor
    private func fail(_ message: String) {
        label.text = message
        Task {
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            self.extensionContext?.completeRequest(returningItems: nil)
        }
    }

    /// A web page's address (Safari and most apps share one); a file's address is a file, not a link.
    private func webLink(_ provider: NSItemProvider) async -> String? {
        guard provider.hasItemConformingToTypeIdentifier(UTType.url.identifier),
              !provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier),
              let item = try? await provider.loadItem(forTypeIdentifier: UTType.url.identifier)
        else { return nil }
        let url = (item as? URL) ?? (item as? String).flatMap(URL.init(string:))
        guard let url, !url.isFileURL else { return nil }
        return url.absoluteString
    }

    private func plainText(_ provider: NSItemProvider) async -> String? {
        guard provider.hasItemConformingToTypeIdentifier(UTType.plainText.identifier),
              !provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier),
              let item = try? await provider.loadItem(forTypeIdentifier: UTType.plainText.identifier)
        else { return nil }
        if let text = item as? String { return text }
        if let data = item as? Data { return String(data: data, encoding: .utf8) }
        return nil
    }

    /// Copies a photo, video or file into the share's folder as `<n>.<ext>`.
    private func copyFile(_ provider: NSItemProvider, into folder: URL, index: Int) async -> [String: String]? {
        guard let type = provider.registeredTypeIdentifiers
            .compactMap({ UTType($0) })
            .first(where: { $0.conforms(to: .data) || $0.conforms(to: .package) })
        else { return nil }
        return await withCheckedContinuation { done in
            _ = provider.loadFileRepresentation(forTypeIdentifier: type.identifier) { url, _ in
                guard let url else { return done.resume(returning: nil) }
                let ext = url.pathExtension.isEmpty ? (type.preferredFilenameExtension ?? "bin") : url.pathExtension
                let stored = "\(index).\(ext.lowercased())"
                do {
                    try FileManager.default.copyItem(at: url, to: folder.appendingPathComponent(stored))
                } catch {
                    return done.resume(returning: nil)
                }
                var name = provider.suggestedName ?? url.deletingPathExtension().lastPathComponent
                if name.isEmpty { name = "Shared" }
                if (name as NSString).pathExtension.isEmpty { name += ".\(ext)" }
                let mime = UTType(filenameExtension: ext)?.preferredMIMEType ?? type.preferredMIMEType ?? ""
                done.resume(returning: ["name": name, "type": mime, "file": stored])
            }
        }
    }

    private func unique(_ texts: [String]) -> [String] {
        var seen = Set<String>()
        return texts.filter { seen.insert($0).inserted }
    }

    /// Opens the app through the responder chain: a share extension has no UIApplication.shared.
    @MainActor
    private func openApp() -> Bool {
        guard let url = URL(string: "projectathena://share") else { return false }
        var responder: UIResponder? = self
        while let current = responder {
            if let application = current as? UIApplication {
                let open = NSSelectorFromString("openURL:options:completionHandler:")
                guard application.responds(to: open) else { return false }
                typealias Open = @convention(c) (AnyObject, Selector, NSURL, NSDictionary, AnyObject?) -> Void
                let call = unsafeBitCast(application.method(for: open), to: Open.self)
                call(application, open, url as NSURL, NSDictionary(), nil)
                return true
            }
            responder = current.next
        }
        return false
    }
}
