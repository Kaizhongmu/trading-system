// One user-initiated, non-interactive observation of a foreground News document.
// Raw AX text exists only in this process. The fixture build excludes all UI APIs.
import Foundation
import CryptoKit
#if !CAPTURE_FIXTURE
import AppKit
import ApplicationServices
#endif

struct Stop: Error {
    let code: String
    init(_ code: String) { self.code = code }
}

struct Node: Decodable {
    let parent: Int?
    let role: String
    var subrole: String? = nil
    var text: String? = nil
    var link: String? = nil
    var selected: Bool? = nil
    var name: String { (text ?? "").trimmingCharacters(in: .whitespacesAndNewlines) }
    func isOneOf(_ roles: [String]) -> Bool { roles.contains(role) || roles.contains(subrole ?? "") }
}

struct Projection: Codable, Equatable {
    let publisher, title, url, publishedLabel, fragmentHash, versionHash: String
    let paragraphs, characters: Int
    let articleRole: String
}

struct Reading {
    let document: Int
    let tab: Int?
    let projection: Projection
}

func hashParts(_ parts: [String]) -> String {
    var hash = SHA256()
    for part in parts {
        hash.update(data: Data("\(part.utf8.count):".utf8))
        hash.update(data: Data(part.utf8))
    }
    return hash.finalize().map { String(format: "%02x", $0) }.joined()
}

func normalize(_ text: String) -> String {
    text.replacingOccurrences(of: "’", with: "'").split(whereSeparator: \.isWhitespace)
        .joined(separator: " ").lowercased()
}

let magazines = ["Forbes", "Barron's", "Bloomberg", "Yahoo Finance", "Reuters",
                 "MarketWatch", "The Wall Street Journal"]
let articleRoles = ["AXArticle", "AXDocumentArticle"]
let documentRoles = articleRoles + ["AXDocument", "AXWebArea", "AXScrollArea"]
let forbidden = ["AXSheet", "AXDialog", "AXPopover", "AXSystemDialog", "AXMenu",
                 "AXAlert", "AXSecureTextField", "AXModal", "AXDrawer", "AXFloatingWindow"]
let outside = ["AXToolbar", "AXTabGroup", "AXTab", "AXSidebar", "AXOutline", "AXSourceList",
               "AXNavigation", "AXLandmarkNavigation", "AXLandmarkComplementary", "AXSearchField",
               "AXList", "AXTable", "AXRow", "AXCell", "AXFeed"]
let paragraphs = ["AXStaticText", "AXText", "AXParagraph"]
let blocked = ["subscribe", "start free trial", "start your free trial", "sign in to read",
               "sign in to continue", "unlock this article", "continue with apple news+",
               "read with apple news+", "this article requires a subscription",
               "订阅以继续阅读", "订阅以阅读", "免费试用", "登入以阅读", "登录以阅读"]
let endMarkers = ["related stories", "more stories", "read next", "recommended for you",
                  "more from this publisher", "相关推荐", "更多报道", "相关阅读"]

// Do not parse the text of a card as a publication label or an article body.
func extract(_ nodes: [Node]) throws -> Reading {
    guard let window = nodes.first, window.role == "AXWindow", window.parent == nil,
          nodes.count <= 3000 else { throw Stop("AX_WINDOW") }
    var skipped = Set<Int>(), inTab = Set<Int>(), caption = Set<Int>()
    var tabs = [Int](), roots = [Int](), scopes = [Int: [Int]]()
    for (i, n) in nodes.enumerated() {
        if n.isOneOf(forbidden) { throw Stop("AX_OVERLAY") }
        if i == 0 { continue }
        guard let p = n.parent, p >= 0 && p < i else { throw Stop("AX_STRUCTURE") }
        if n.role == "AXTabGroup" || inTab.contains(p) { inTab.insert(i) }
        if n.isOneOf(["AXTab"]) || (inTab.contains(i) && n.role == "AXRadioButton") {
            tabs.append(i)
        }
        let label = normalize(n.name)
        if skipped.contains(p) || n.isOneOf(outside) ||
            (n.role == "AXGroup" && ["following", "关注", "已关注"].contains(label)) {
            skipped.insert(i)
            continue
        }
        if blocked.contains(where: { label.hasPrefix($0) }) { throw Stop("AX_RESTRICTED") }
        if caption.contains(p) || n.isOneOf(["AXImage", "AXCaption", "AXFigure", "AXLink", "AXButton"]) ||
            (n.role == "AXGroup" && ["caption", "photo credit", "image description", "图片说明", "圖片說明"]
                .contains(where: { label.contains($0) })) { caption.insert(i) }
        if n.isOneOf(documentRoles) { roots.append(i) }
        if !n.name.isEmpty && n.isOneOf(paragraphs + ["AXHeading", "AXLink", "AXImage", "AXButton"]) {
            var current = n.parent
            var depth = 0
            while let index = current {
                guard depth < 100 else { throw Stop("AX_LIMIT") }
                if nodes[index].isOneOf(documentRoles) { scopes[index, default: []].append(i) }
                current = nodes[index].parent
                depth += 1
            }
        }
    }
    let selected = tabs.filter { nodes[$0].selected == true }
    guard (tabs.isEmpty && inTab.isEmpty) || selected.count == 1 else { throw Stop("AX_TAB") }
    let tab = selected.first
    let labels = [window.name, tab.map { nodes[$0].name } ?? ""].map(normalize)
    let explicit = roots.filter { nodes[$0].isOneOf(articleRoles) }
    let documents = roots.filter { nodes[$0].isOneOf(["AXWebArea", "AXDocument"]) }
    let candidates = !explicit.isEmpty ? explicit : (!documents.isEmpty ? documents : roots)
    var readings: [Reading] = []
    for root in candidates {
        guard let scope = scopes[root] else { continue }
        let top = Array(scope.prefix(16))
        let names = magazines.filter { name in top.contains { normalize(nodes[$0].name) == normalize(name) } }
        guard names.count == 1 else { continue }
        let publisher = names[0]
        let headings = top.filter { i in
            let n = nodes[i], name = normalize(n.name)
            guard !caption.contains(i), n.isOneOf(["AXHeading", "AXStaticText"]),
                  !name.isEmpty, name != normalize(publisher), n.name.utf8.count <= 768 else { return false }
            let anchors = [name, name + " — " + normalize(publisher), name + " - " + normalize(publisher),
                           name + " — apple news", name + " - apple news"]
            return tab == nil ? anchors.contains(labels[0]) : anchors.contains(labels[1])
        }
        guard headings.count == 1, let header = headings.first else { continue }
        let title = nodes[header].name
        var urls: Set<String> = []
        var ancestor: Int? = root
        while let i = ancestor {
            if let url = nodes[i].link, !url.isEmpty { urls.insert(url) }
            ancestor = nodes[i].parent
        }
        guard urls.count <= 1 else { throw Stop("AX_ORIGINAL") }
        let url = urls.first ?? ""
        // Without a document URL only an explicit AX article with an anchored
        // heading is inspectable. Its local locator will remain unresolved.
        guard !url.isEmpty || (nodes[root].isOneOf(articleRoles) && nodes[header].isOneOf(["AXHeading"]))
            else { throw Stop("AX_ORIGINAL") }
        let imageLabels = Set(scope.filter { nodes[$0].role == "AXImage" }.map { normalize(nodes[$0].name) })
        var seen: Set<String> = [], body: [String] = [], metadata: Set<String> = []
        var version = [publisher, title, url]
        for i in scope {
            let n = nodes[i], name = normalize(n.name)
            if endMarkers.contains(name) { break }
            if caption.contains(i) || imageLabels.contains(name) { continue }
            version += [n.role, n.name]
            if i != header, top.contains(i), n.name.count <= 96,
               n.name.range(of: #"^(Published(?: on)?|首次发布|刊发时间)[ :：]+(?:\d{4}-\d\d-\d\d|[A-Za-z]{3,9} \d{1,2}, \d{4})[0-9AMPTEDZ .,+:\-]*$"#,
                            options: [.regularExpression, .caseInsensitive]) != nil {
                metadata.insert(n.name)
                continue
            }
            if i <= header || !n.isOneOf(paragraphs) || n.isOneOf(["AXHeading"]) ||
                name == normalize(title) || name == normalize(publisher) { continue }
            for line in n.name.split(whereSeparator: \.isNewline) {
                let text = String(line), key = normalize(text)
                guard key.count >= 60, text.unicodeScalars.filter({ CharacterSet.letters.contains($0) }).count >= 30,
                      key.rangeOfCharacter(from: CharacterSet(charactersIn: ".!?。！？")) != nil,
                      seen.insert(key).inserted else { continue }
                body.append(text)
            }
        }
        let projection = Projection(publisher: publisher, title: title, url: url,
            publishedLabel: metadata.count == 1 ? metadata.first! : "",
            fragmentHash: body.isEmpty ? "" : hashParts(body), versionHash: hashParts(version),
            paragraphs: body.count, characters: body.reduce(0) { $0 + $1.count },
            articleRole: nodes[root].isOneOf(articleRoles) ? "article" : "document")
        readings.append(Reading(document: root, tab: tab, projection: projection))
    }
    guard readings.count == 1 else { throw Stop("AX_ARTICLE") }
    return readings[0]
}

func emit(_ value: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: value) {
        FileHandle.standardOutput.write(data)
    }
}

func object(_ value: Projection) throws -> Any {
    try JSONSerialization.jsonObject(with: JSONEncoder().encode(value))
}

#if CAPTURE_FIXTURE
#if !CAPTURE_BATCH
// Compile-time separation. The fixture reader cannot call any desktop routine.
do {
    let raw = FileHandle.standardInput.readDataToEndOfFile()
    let nodes = try JSONDecoder().decode([Node].self, from: raw)
    emit(["projection": try object(extract(nodes).projection)])
} catch {
    emit(["error": (error as? Stop)?.code ?? "AX_STRUCTURE"])
}
#endif
#else
let expectedBundle = "com.apple.news", expectedPath = "/System/Applications/News.app"
func micros() -> Int64 { Int64(Date().timeIntervalSince1970 * 1_000_000) }
func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else { return nil }
    return value
}
func child(_ owner: AXUIElement, _ name: String) throws -> AXUIElement {
    guard let x = attribute(owner, name), CFGetTypeID(x) == AXUIElementGetTypeID()
        else { throw Stop("AX_WINDOW") }
    return x as! AXUIElement
}
func string(_ value: Any?) -> String {
    if let text = value as? String { return text }
    if let attr = value as? NSAttributedString { return attr.string }
    if let url = value as? URL { return url.absoluteString }
    return ""
}

func news() throws -> NSRunningApplication {
    guard let session = CGSessionCopyCurrentDictionary() as? [String: Any],
          session[kCGSessionOnConsoleKey as String] as? Bool == true,
          session[kCGSessionLoginDoneKey as String] as? Bool == true,
          (session[kCGSessionUserIDKey as String] as? NSNumber)?.uint32Value == getuid(),
          session["CGSSessionScreenIsLocked"] as? Bool != true else { throw Stop("AX_LOCKED") }
    guard let front = NSWorkspace.shared.frontmostApplication, front.isActive, !front.isHidden,
          !front.isTerminated, front.bundleIdentifier?.lowercased() == expectedBundle,
          front.bundleURL?.standardizedFileURL.path == expectedPath,
          front.executableURL?.standardizedFileURL.path == expectedPath + "/Contents/MacOS/News"
        else { throw Stop("AX_FOCUS") }
    return front
}

final class Session {
    let pid: pid_t
    let application, window: AXUIElement
    let deadline: TimeInterval
    var interrupted = false

    init(seconds: TimeInterval = 16) throws {
        guard AXIsProcessTrusted() else { throw Stop("AX_PERMISSION") }
        pid = try news().processIdentifier
        application = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(application, 0.8)
        window = try child(application, "AXFocusedWindow")
        deadline = ProcessInfo.processInfo.systemUptime + seconds
        try guardPage()
    }

    func guardPage() throws {
        guard ProcessInfo.processInfo.systemUptime <= deadline else { throw Stop("AX_LIMIT") }
        guard !interrupted, try news().processIdentifier == pid else { throw Stop("AX_FOCUS") }
        guard AXIsProcessTrusted() else { throw Stop("AX_PERMISSION") }
        guard CFEqual(window, try child(application, "AXFocusedWindow")),
              CFEqual(window, try child(application, "AXMainWindow")),
              string(attribute(window, "AXRole")) == "AXWindow",
              string(attribute(window, "AXSubrole")) == "AXStandardWindow",
              attribute(window, "AXMinimized") as? Bool != true,
              attribute(window, "AXModal") as? Bool != true,
              (attribute(window, "AXSheets") as? [AXUIElement] ?? []).isEmpty
            else { throw Stop("AX_WINDOW") }
        if let focus = try? child(application, "AXFocusedUIElement"),
           ["AXTextField", "AXTextArea", "AXSecureTextField", "AXSearchField", "AXMenu"]
              .contains(string(attribute(focus, "AXRole"))) { throw Stop("AX_OVERLAY") }
    }

    func scan() throws -> (Reading, AXUIElement, AXUIElement?, Int64) {
        try guardPage()
        var nodes: [Node] = [], elements: [AXUIElement] = []
        var visited: [CFHashCode: [AXUIElement]] = [:]
        var pending: [(AXUIElement, Int?, Int)] = [(window, nil, 0)]
        var bytes = 0
        let initialTabs = attribute(window, "AXTabs") as? [AXUIElement] ?? []
        let names = ["AXRole", "AXSubrole", "AXChildren", "AXVisibleChildren", "AXContents", "AXHidden"]
        while let (element, parent, depth) = pending.popLast() {
            let key = CFHash(element)
            if visited[key]?.contains(where: { CFEqual($0, element) }) == true { continue }
            visited[key, default: []].append(element)
            guard depth < 100, nodes.count < 3000, pending.count < 12000,
                  ProcessInfo.processInfo.systemUptime <= deadline else { throw Stop("AX_LIMIT") }
            guard try news().processIdentifier == pid else { throw Stop("AX_FOCUS") }
            guard CFEqual(window, try child(application, "AXFocusedWindow")) else { throw Stop("AX_WINDOW") }
            if nodes.count % 16 == 0 {
                _ = RunLoop.current.run(mode: .default, before: Date())
                try guardPage()
            }
            var process: pid_t = 0
            guard AXUIElementGetPid(element, &process) == .success && process == pid
                else { throw Stop("AX_WINDOW") }
            var raw: CFArray?
            let status = AXUIElementCopyMultipleAttributeValues(element, names as CFArray,
                AXCopyMultipleAttributeOptions(rawValue: 0), &raw)
            var values = status == .success ? raw as? [Any] : nil
            if values?.count != names.count || values?.first as? String == nil {
                values = names.map { attribute(element, $0) ?? NSNull() }
            }
            guard let fields = values, let role = fields[0] as? String else { throw Stop("AX_STRUCTURE") }
            if fields[5] as? Bool == true { continue }
            var n = Node(parent: parent, role: role, subrole: fields[1] as? String)
            if role == "AXRadioButton" && initialTabs.contains(where: { CFEqual($0, element) }) {
                n.subrole = "AXTab"
            }
            guard !n.isOneOf(forbidden) else { throw Stop("AX_OVERLAY") }
            if n.isOneOf(paragraphs + ["AXHeading", "AXWindow", "AXGroup", "AXLink", "AXButton",
                                       "AXImage", "AXTab", "AXRadioButton"]) {
                // Never query editable controls or the clipboard.
                let attributes = n.role == "AXWindow" ? ["AXTitle"] :
                    (n.isOneOf(paragraphs + ["AXHeading"]) ?
                        ["AXValue", "AXDescription", "AXTitle"] : ["AXTitle", "AXDescription"])
                for field in attributes {
                    let text = string(attribute(element, field))
                    if !text.isEmpty { n.text = text; break }
                }
            }
            if n.isOneOf(["AXWindow"] + documentRoles) {
                let document = string(attribute(element, "AXDocument"))
                let url = string(attribute(element, "AXURL"))
                if !document.isEmpty && !url.isEmpty && document != url { throw Stop("AX_ORIGINAL") }
                n.link = !document.isEmpty ? document : url
            }
            if n.isOneOf(["AXTab", "AXRadioButton"]) {
                n.selected = (attribute(element, "AXSelected") as? Bool == true ||
                             attribute(element, "AXValue") as? Int == 1)
            }
            bytes += (n.text?.utf8.count ?? 0) + (n.link?.utf8.count ?? 0)
            guard bytes < 2_000_000 else { throw Stop("AX_LIMIT") }
            let index = nodes.count
            nodes.append(n)
            elements.append(element)
            var children = [2, 3, 4].flatMap { fields[$0] as? [AXUIElement] ?? [] }
            if index == 0 { children += initialTabs }
            for each in children.reversed() { pending.append((each, index, depth + 1)) }
        }
        try guardPage()
        let reading = try extract(nodes)
        let tab = reading.tab.map { elements[$0] }
        let windowTabs = attribute(window, "AXTabs") as? [AXUIElement] ?? []
        guard initialTabs.count == windowTabs.count &&
                zip(initialTabs, windowTabs).allSatisfy({ CFEqual($0.0, $0.1) }) else { throw Stop("AX_TAB") }
        if !windowTabs.isEmpty {
            let selected = windowTabs.filter {
                attribute($0, "AXSelected") as? Bool == true || attribute($0, "AXValue") as? Int == 1
            }
            guard let tab, selected.count == 1, CFEqual(selected[0], tab) else { throw Stop("AX_TAB") }
        }
        return (reading, elements[reading.document], tab, micros())
    }
}

func watchFront<Result>(_ session: Session, _ work: () throws -> Result) rethrows -> Result {
    let center = NSWorkspace.shared.notificationCenter
    let focus = center.addObserver(forName: NSWorkspace.didDeactivateApplicationNotification,
        object: nil, queue: .main) { notification in
            if let app = notification.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication,
               app.processIdentifier == session.pid { session.interrupted = true }
        }
    let sleep = center.addObserver(forName: NSWorkspace.sessionDidResignActiveNotification,
        object: nil, queue: .main) { _ in session.interrupted = true }
    let desktop = DistributedNotificationCenter.default()
    let locked = desktop.addObserver(forName: Notification.Name("com.apple.screenIsLocked"),
        object: nil, queue: .main) { _ in session.interrupted = true }
    defer { center.removeObserver(focus); center.removeObserver(sleep); desktop.removeObserver(locked) }
    return try work()
}

func capture(_ session: Session) throws -> [String: Any] {
    let (first, document, tab, t1) = try session.scan()
    RunLoop.current.run(until: Date().addingTimeInterval(0.18))
    let (last, current, currentTab, t2) = try session.scan()
    guard t1 < t2, CFEqual(document, current), first.projection == last.projection
        else { throw Stop("AX_CHANGED") }
    if let tab {
        guard let currentTab, CFEqual(tab, currentTab) else { throw Stop("AX_TAB") }
    } else if currentTab != nil { throw Stop("AX_TAB") }
    try session.guardPage()
    return ["app": expectedBundle, "bundlePath": expectedPath, "pid": session.pid,
            "windowRef": String(CFHash(session.window)), "documentRef": String(CFHash(document)),
            "tabRef": tab.map { String(CFHash($0)) } ?? "untabbed",
            "firstAt": t1, "secondAt": t2, "first": try object(first.projection),
            "second": try object(last.projection)]
}

#if !CAPTURE_BATCH
let args = CommandLine.arguments
guard args.count == 3, args[1] == "--front-document-only",
      args[2].range(of: #"^[a-f0-9]{32}$"#, options: .regularExpression) != nil else { exit(64) }
do {
    let session = try Session()
    var result = try watchFront(session) { try capture(session) }
    result["nonce"] = args[2]
    emit(result)
} catch {
    emit(["nonce": args[2], "error": (error as? Stop)?.code ?? "AX_STRUCTURE"])
}
#endif
#endif
