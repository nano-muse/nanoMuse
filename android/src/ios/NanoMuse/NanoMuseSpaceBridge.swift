import WebKit

struct NanoMuseSpacePreview: Identifiable {
    let files: NanoMuseSpaceFiles
    let account: String
    var id: NanoMuseSpaceID { files.id }

    @MainActor
    func visible() async -> Bool {
        guard id.valid, await ChatStore.shared.getSession(id.sessionId) != nil else { return false }
        return account == NanoMuseAccountData.shared.current && NanoMuseSync.shared.shows(id.sessionId)
    }

    /// A lock or account switch can happen while the page is waiting for a file operation.
    @MainActor
    var accessible: Bool {
        let locks = SessionLockStore.shared
        return account == NanoMuseAccountData.shared.current && !locks.appIsLocked && !locks.isVisuallyLocked(id.sessionId)
    }
}

/// The user content controller owns this handler. It holds no reference back to the web view.
@MainActor
final class NanoMuseSpaceBridge: NSObject, WKScriptMessageHandlerWithReply {
    private let preview: NanoMuseSpacePreview
    private var previous: Task<Void, Never>?
    private var document = NanoMuseSpaceDocument()

    init(_ preview: NanoMuseSpacePreview) { self.preview = preview }

    func documentChanged() {
        document.retire()
        document = NanoMuseSpaceDocument()
        previous = nil
    }

    func install(in webView: WKWebView) {
        guard let data = try? JSONEncoder().encode(preview.files.page.path),
              let path = String(data: data, encoding: .utf8) else { return }
        let controller = webView.configuration.userContentController
        controller.addScriptMessageHandler(self, contentWorld: .page, name: "nmSpaceMessages")
        let script = """
        (() => {
          if (location.protocol !== 'file:' || location.host ||
              decodeURIComponent(location.pathname) !== \(path)) return;
          const request = body => window.webkit.messageHandlers.nmSpaceMessages.postMessage(body);
          function json(key, value) {
            if (['undefined', 'function', 'symbol', 'bigint'].includes(typeof value) ||
                (typeof value === 'number' && !Number.isFinite(value))) throw new TypeError('invalid_json');
            return value;
          }
          let revision = 'missing';
          window.nanoMuseSpace = Object.freeze({
            async getState() {
              const reply = await request('get');
              const split = reply.indexOf(':');
              const value = JSON.parse(reply.slice(split + 1));
              revision = reply.slice(0, split);
              return value;
            },
            async setState(value) {
              const text = JSON.stringify(value, json);
              if (text.length > 1048576) throw new RangeError('too_large');
              try {
                revision = await request('set:' + revision + ':' + text);
              } catch (cause) {
                if (!String(cause).includes('conflict')) throw cause;
                const error = new Error('conflict');
                error.code = 'conflict';
                error.unsavedValue = JSON.parse(text);
                throw error;
              }
            }
          });
        })();
        """
        controller.addUserScript(WKUserScript(source: script, injectionTime: .atDocumentStart, forMainFrameOnly: true))
    }

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        guard preview.files.accepts(message.frameInfo.request.url, mainFrame: message.frameInfo.isMainFrame),
              let request = message.body as? String else {
            replyHandler(nil, "invalid_request")
            return
        }
        // Keep the order of calls even if the page sends a second write without awaiting the first.
        previous = Task { [weak self, weak web = message.webView, previous, preview, document] in
            await previous?.value
            guard await preview.visible(), preview.accessible, self?.document === document,
                  web?.window != nil, preview.files.accepts(web?.url, mainFrame: true) else {
                replyHandler(nil, "unavailable")
                return
            }
            do {
                let result = try await Task.detached(priority: .userInitiated) {
                    try preview.files.handle(request, document: document)
                }.value
                guard self?.document === document, preview.accessible else { replyHandler(nil, "unavailable"); return }
                replyHandler(result, nil)
            } catch let error as NanoMuseSpaceFiles.Failure {
                replyHandler(nil, error.rawValue)
            } catch {
                replyHandler(nil, "unavailable")
            }
        }
    }
}
