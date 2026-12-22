import AppKit
import WebKit

@main
final class Research: NSObject, NSApplicationDelegate, WKNavigationDelegate {
    private let files = Bundle.main.resourceURL!.appendingPathComponent("Web", isDirectory: true)
    private let local = Bundle.main.bundleURL.deletingLastPathComponent()
    private let documents = ["review.html", "index.html", "daily.html", "live.html"]
    private var window: NSWindow!
    private var web: WKWebView!
    private var home: NSButton!
    private var fileWatch: DispatchSourceFileSystemObject?
    private var expiry: Timer?
    private var generation = 0
    private var shown = false
    private var failed = false

    #if DESK_TEST
    private var testStep = 0
    private let wantsData = CommandLine.arguments.contains("--with-pack")
    #endif

    static func main() {
        let delegate = Research()
        let app = NSApplication.shared
        app.delegate = delegate
        #if DESK_TEST
        app.setActivationPolicy(.prohibited)
        #else
        app.setActivationPolicy(.regular)
        #endif
        withExtendedLifetime(delegate) { app.run() }
    }

    private func menus() {
        let main = NSMenu()
        let menu = NSMenu()
        let appItem = NSMenuItem()
        main.addItem(appItem)
        appItem.submenu = menu
        menu.addItem(withTitle: "回到候选审阅", action: #selector(goHome), keyEquivalent: "1").target = self
        menu.addItem(.separator())
        menu.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        menu.addItem(withTitle: "退出交易研究", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let edit = NSMenu(title: "编辑")
        let editItem = NSMenuItem()
        main.addItem(editItem)
        editItem.submenu = edit
        for (name, action, key) in [("复制", "copy:", "c"), ("粘贴", "paste:", "v"),
                                    ("全选", "selectAll:", "a")] {
            edit.addItem(withTitle: name, action: Selector(action), keyEquivalent: key)
        }
        NSApp.mainMenu = main
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        menus()
        let available = NSScreen.main?.visibleFrame.size ?? NSSize(width: 1152, height: 800)
        let frame = NSRect(x: 0, y: 0, width: min(1240, available.width - 48),
                           height: min(880, available.height - 64))
        window = NSWindow(contentRect: frame, styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.title = "交易研究"
        window.minSize = NSSize(width: 520, height: 460)
        window.center()
        let accessory = NSTitlebarAccessoryViewController()
        let bar = NSView(frame: NSRect(x: 0, y: 0, width: 135, height: 24))
        home = NSButton(title: "回到候选审阅  ⌘1", target: self, action: #selector(goHome))
        home.bezelStyle = .rounded
        home.controlSize = .small
        home.frame = bar.bounds.insetBy(dx: 3, dy: 0)
        home.isHidden = true
        bar.addSubview(home)
        accessory.view = bar
        accessory.layoutAttribute = .right
        window.addTitlebarAccessoryViewController(accessory)

        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        web = WKWebView(frame: frame, configuration: config)
        web.navigationDelegate = self
        web.allowsBackForwardNavigationGestures = false
        window.contentView = web
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(checkCurrent),
            name: NSWorkspace.didWakeNotification, object: nil)
        #if DESK_TEST
        DispatchQueue.main.asyncAfter(deadline: .now() + 30) { exit(3) }
        #else
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        #endif
        goHome()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
    func applicationDidBecomeActive(_ notification: Notification) { checkCurrent() }

    private func load(_ file: String) {
        web.loadFileURL(files.appendingPathComponent(file), allowingReadAccessTo: files)
    }
    @objc private func goHome() { load("review.html") }

    private func permitted(_ url: URL?) -> Bool {
        guard let value = url, value.isFileURL else { return false }
        return documents.contains { files.appendingPathComponent($0).absoluteURL == value.absoluteURL }
    }

    func webView(_ view: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        let allow = action.targetFrame?.isMainFrame == true && !action.shouldPerformDownload &&
            permitted(action.request.url)
        decisionHandler(allow ? .allow : .cancel)
    }

    func webView(_ view: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let allow = response.isForMainFrame && permitted(response.response.url) &&
            response.canShowMIMEType && response.response.mimeType == "text/html"
        decisionHandler(allow ? .allow : .cancel)
    }

    func webView(_ view: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        generation += 1
        cancelObservation()
        view.isHidden = true
    }

    func webView(_ view: WKWebView, didFinish navigation: WKNavigation!) {
        guard permitted(view.url), let file = view.url?.lastPathComponent else { return }
        let isHome = file == documents[0]
        window.title = (view.title ?? "交易研究") + "  ·  本机"
        home.isHidden = isHome
        if isHome { presentCandidate() }
        else { ready(false) }
    }

    private func pack() -> ReviewPack? {
        let info = Bundle.main.infoDictionary
        return ReviewPack.read(at: local, expected: info?["ReviewSHA256"] as? String ?? "",
                               batch: info?["ReviewBatch"] as? String ?? "", now: Date())
    }

    private func cancelObservation() {
        expiry?.invalidate()
        expiry = nil
        fileWatch?.cancel()
        fileWatch = nil
        shown = false
    }

    private func presentCandidate() {
        guard !failed, let item = pack() else { ready(false); return }
        let fd = open(local.appendingPathComponent("review.json").path, O_EVTONLY | O_NOFOLLOW)
        guard fd >= 0 else { ready(false); return }
        let watch = DispatchSource.makeFileSystemObjectSource(fileDescriptor: fd,
            eventMask: [.write, .delete, .rename, .extend, .attrib, .link, .revoke], queue: .main)
        fileWatch = watch
        let current = generation
        watch.setEventHandler { [weak self] in
            guard let self = self, self.generation == current else { return }
            self.withdraw()
        }
        watch.setCancelHandler { close(fd) }
        watch.resume()
        expiry = Timer.scheduledTimer(withTimeInterval: max(0.001, item.until.timeIntervalSinceNow),
                                     repeats: false) { [weak self] _ in
            guard self?.generation == current else { return }
            self?.withdraw()
        }
        web.callAsyncJavaScript("return globalThis.CandidateDesk.accept(raw)",
            arguments: ["raw": item.text], in: nil, in: .page) { [weak self] answer in
            guard let self = self, self.generation == current else { return }
            guard case .success(let result) = answer, (result as? Bool) == true,
                  self.pack() != nil else { self.withdraw(); return }
            self.ready(true)
        }
    }

    private func withdraw() {
        failed = true
        web.isHidden = true
        generation += 1
        cancelObservation()
        goHome()
    }

    @objc private func checkCurrent() {
        guard shown, web != nil else { return }
        web.isHidden = true
        if pack() == nil { withdraw() }
        else { web.isHidden = false }
    }

    private func ready(_ hasData: Bool) {
        shown = hasData
        web.isHidden = false
        #if DESK_TEST
        testPage(hasData)
        #endif
    }

    #if DESK_TEST
    // Only in an isolated QA executable. No values or raw disclosures are returned.
    private func testPage(_ hasData: Bool) {
        let names = documents + [documents[0]]
        guard testStep < names.count, web.url?.lastPathComponent == names[testStep],
              hasData == (names[testStep] == documents[0] && wantsData) else { exit(4) }
        let checks = [
            wantsData ? "!!document.querySelector('.company') && document.querySelector('#empty').hidden"
                      : "!document.querySelector('#empty').hidden && !document.querySelector('.company')",
            "!!document.querySelector('#w-barrier')", "!!document.querySelector('.daily [role=tab]')",
            "!!document.querySelector('#pause-title')"
        ]
        let i = testStep % documents.count
        let code = i == 0 ? checks[i] :
            checks[i] + " && !window.CandidateDesk && document.querySelector('#status span').textContent === '等待接入'"
        web.evaluateJavaScript(code) { [weak self] value, error in
            guard let self = self, error == nil, (value as? Bool) == true else { exit(5) }
            self.testStep += 1
            if self.testStep == names.count {
                print("Native review and three isolated pages passed")
                exit(0)
            }
            self.load(names[self.testStep])
        }
    }
    #endif
}
