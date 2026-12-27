import UIKit

/// The Share Extension's principal view controller.
class ShareViewController: UIViewController {

    /// Set to true once async processing + redirect is done, so viewDidAppear can dismiss.
    private var processingDone = false

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .clear
        NSLog("[ShareExt] viewDidLoad — starting processing")

        Task { @MainActor in
            let vm = ShareViewModel()
            let items = (extensionContext?.inputItems as? [NSExtensionItem]) ?? []
            NSLog("[ShareExt] inputItems count: %d", items.count)
            await vm.processExtensionItems(items)
            let saved = vm.save()
            NSLog("[ShareExt] save() returned: %@", saved ? "true" : "false")

            // Verify what was saved
            if let pending = SharedContainerStore.loadPendingShare() {
                NSLog("[ShareExt] Verified pending share: %d items", pending.items.count)
                for (i, item) in pending.items.enumerated() {
                    NSLog("[ShareExt]   item[%d] kind=%@ value=%@", i, item.kind.rawValue, String(item.value.prefix(100)))
                }
            } else {
                NSLog("[ShareExt] WARNING: loadPendingShare returned nil after save!")
            }

            // Verify shared file directory
            if let dir = SharedContainerStore.sharedFileDirectory {
                let files = (try? FileManager.default.contentsOfDirectory(atPath: dir.path)) ?? []
                NSLog("[ShareExt] Shared file dir: %@ — files: %@", dir.path, files.description)
            } else {
                NSLog("[ShareExt] WARNING: sharedFileDirectory is nil!")
            }

            // Verify sharedDefaults accessible
            if let defaults = SharedContainerStore.sharedDefaults {
                let hasKey = defaults.data(forKey: "pendingShare") != nil
                NSLog("[ShareExt] sharedDefaults accessible, pendingShare key present: %@", hasKey ? "YES" : "NO")
            } else {
                NSLog("[ShareExt] WARNING: sharedDefaults is nil — App Group not configured?")
            }

            await redirectToHostApp()

            // Mark done and dismiss — if viewDidAppear already ran, dismiss now
            processingDone = true
            NSLog("[ShareExt] Processing done, completing request")
            extensionContext?.completeRequest(returningItems: [])
        }
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        // Only dismiss if async processing is already done.
        // If not done yet, the Task completion above will dismiss.
        if processingDone {
            NSLog("[ShareExt] viewDidAppear — processingDone, completing request")
            extensionContext?.completeRequest(returningItems: [])
        } else {
            NSLog("[ShareExt] viewDidAppear — processing still in progress, deferring dismiss")
        }
    }

    // MARK: - Redirect to main app

    @MainActor
    private func redirectToHostApp() async {
        // nanoMuse: the scheme the system knows the app by (Info.plist); inside, the app reads it as its minis:// form
        guard let url = URL(string: "nanomuse://share") else {
            NSLog("[ShareExt] ERROR: Failed to create nanomuse://share URL")
            return
        }

        let selectorOpenURL = sel_registerName("openURL:")
        var responder: UIResponder? = self
        var found = false
        while responder != nil {
            if let application = responder as? UIApplication {
                NSLog("[ShareExt] Found UIApplication in responder chain, opening URL")
                found = true
                if #available(iOS 18.0, *) {
                    await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
                        var resumed = false
                        let finish: () -> Void = {
                            guard !resumed else { return }
                            resumed = true
                            continuation.resume()
                        }
                        application.open(url, options: [:]) { _ in
                            DispatchQueue.main.async { finish() }
                        }
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { finish() }
                    }
                } else {
                    application.perform(selectorOpenURL, with: url)
                    try? await Task.sleep(nanoseconds: 150_000_000)
                }
                break
            }
            responder = responder?.next
        }
        if !found {
            NSLog("[ShareExt] WARNING: UIApplication not found in responder chain!")
        }
    }
}
