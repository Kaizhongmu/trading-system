// Concatenated after NewsCapture.swift with CAPTURE_BATCH. One pre-approved
// request is read per receipt, so a failed persistence callback stops dispatch.
#if CAPTURE_BATCH
struct BatchTarget: Decodable {
    let nonce, plan, item, publisher, title, url, version: String
    func check(_ ticket: String, planID: String, mode: String) throws {
        let hash = hashParts([mode, plan, item, nonce, publisher, title, url, version])
        guard planID == plan, hash == ticket, magazines.contains(publisher),
              !title.isEmpty, title.utf8.count <= 768, !title.contains("\n"),
              nonce.range(of: #"^[a-f0-9]{32}$"#, options: .regularExpression) != nil,
              item.range(of: #"^[a-f0-9]{24}$"#, options: .regularExpression) != nil,
              url.range(of: #"^https://(?:apple\.news|news\.apple\.com)/A[A-Za-z0-9_-]{5,127}\z"#,
                        options: .regularExpression) != nil,
              version.isEmpty || version.range(of: #"^[a-f0-9]{64}$"#, options: .regularExpression) != nil
        else { throw Stop("AX_APPROVAL") }
    }
    func match(_ observed: Projection) throws {
        guard observed.publisher == publisher, observed.title == title, observed.url == url
            else { throw Stop("AX_EXPECTED") }
        guard version.isEmpty || observed.versionHash == version else { throw Stop("AX_VERSION") }
    }
}

func reply(_ fields: [String: Any]) {
    emit(fields)
    FileHandle.standardOutput.write(Data([10]))
}

#if CAPTURE_FIXTURE
// This build has no imports of AppKit, CoreServices or Accessibility.
struct BatchFixture: Decodable {
    let target: BatchTarget
    let ticket, mode, planID: String
    let before, after: [Node]
}
do {
    let fixture = try JSONDecoder().decode(BatchFixture.self, from: FileHandle.standardInput.readDataToEndOfFile())
    try fixture.target.check(fixture.ticket, planID: fixture.planID, mode: fixture.mode)
    let a = try extract(fixture.before).projection, b = try extract(fixture.after).projection
    guard a == b else { throw Stop("AX_CHANGED") }
    try fixture.target.match(a)
    reply(["version": a.versionHash, "paragraphs": a.paragraphs])
} catch {
    reply(["error": (error as? Stop)?.code ?? "AX_STRUCTURE"])
}
#else
import CoreServices

// This is a direct Get URL event to the current News PID. No Launch Services,
// URL handler lookup, application activation, generic open or control press.
func sendApproved(_ target: BatchTarget, in session: Session) throws {
    let gurl: AEEventClass = 0x4755524c  // 'GURL'
    let pid = session.pid
    let permitted = DispatchSemaphore(value: 0)
    DispatchQueue.global().async {
        let destination = NSAppleEventDescriptor(processIdentifier: pid)
        if let desc = destination.aeDesc,
           AEDeterminePermissionToAutomateTarget(desc, gurl, gurl, false) == noErr {
            permitted.signal()
        }
    }
    let stop = ProcessInfo.processInfo.systemUptime + 1.5
    while permitted.wait(timeout: .now()) != .success {
        try session.guardPage()
        guard ProcessInfo.processInfo.systemUptime < stop else { throw Stop("AX_AUTOMATION") }
        RunLoop.current.run(until: Date().addingTimeInterval(0.025))
    }
    let event = NSAppleEventDescriptor(eventClass: gurl, eventID: gurl,
        targetDescriptor: NSAppleEventDescriptor(processIdentifier: pid),
        returnID: AEReturnID(kAutoGenerateReturnID), transactionID: AETransactionID(kAnyTransactionID))
    event.setParam(NSAppleEventDescriptor(string: target.url), forKeyword: AEKeyword(keyDirectObject))
    try session.guardPage()
    do {
        let result = try event.sendEvent(options: [.waitForReply, .neverInteract, .dontRecord], timeout: 3)
        guard (result.paramDescriptor(forKeyword: AEKeyword(keyErrorNumber))?.int32Value ?? 0) == 0
            else { throw Stop("AX_OPEN_FAILED") }
    } catch { throw Stop("AX_OPEN_FAILED") }
    try session.guardPage()
}

func matchesPage(_ target: BatchTarget, in session: Session) throws -> Bool {
    let window = session.window
    let url = string(attribute(window, "AXDocument"))
    if !url.isEmpty { return url == target.url }
    let tabs = attribute(window, "AXTabs") as? [AXUIElement] ?? []
    let selected = tabs.filter {
        attribute($0, "AXSelected") as? Bool == true || attribute($0, "AXValue") as? Int == 1
    }
    guard tabs.isEmpty || selected.count == 1 else { throw Stop("AX_TAB") }
    let element = selected.first ?? window
    let title = string(attribute(element, "AXTitle"))
    let label = normalize(title.isEmpty ? string(attribute(element, "AXDescription")) : title)
    let name = normalize(target.title), publisher = normalize(target.publisher)
    return [name, name+" — "+publisher, name+" - "+publisher,
            name+" — apple news", name+" - apple news"].contains(label)
}

func runBatch(_ session: Session, mode: String, planID: String, tickets: [String]) throws {
    var consumed: Set<String> = []
    var previous: BatchTarget?
    for ticket in tickets {
        guard let line = readLine(), line.utf8.count <= 4096 else { throw Stop("AX_BATCH_STOPPED") }
        let target = try JSONDecoder().decode(BatchTarget.self, from: Data(line.utf8))
        try target.check(ticket, planID: planID, mode: mode)
        guard consumed.insert(target.item).inserted else { throw Stop("AX_APPROVAL") }
        RunLoop.current.run(until: Date().addingTimeInterval(0.04))
        try session.guardPage()
        let automatic = mode == "--open-approved"
        let already = try matchesPage(target, in: session)
        if !automatic && previous == nil && !already { throw Stop("AX_EXPECTED") }
        if automatic && !already {
            // Never navigate past an unexpected change after the previous receipt.
            if let previous, try !matchesPage(previous, in: session) { throw Stop("AX_CHANGED") }
            try sendApproved(target, in: session)
        }
        if automatic || previous != nil {
            let end = ProcessInfo.processInfo.systemUptime + (automatic ? 12 : 60)
            while try !matchesPage(target, in: session) {
                try session.guardPage()
                if !automatic, let previous, try !matchesPage(previous, in: session) {
                    throw Stop("AX_EXPECTED")
                }
                guard ProcessInfo.processInfo.systemUptime < end else { throw Stop("AX_BATCH_LIMIT") }
                RunLoop.current.run(until: Date().addingTimeInterval(0.15))
            }
        }
        RunLoop.current.run(until: Date().addingTimeInterval(0.3))
        try session.guardPage()
        guard try matchesPage(target, in: session) else { throw Stop("AX_CHANGED") }
        let start = micros()
        var receipt = try capture(session)
        guard let raw = receipt["first"] else { throw Stop("AX_STRUCTURE") }
        let projection = try JSONDecoder().decode(Projection.self, from: JSONSerialization.data(withJSONObject: raw))
        try target.match(projection)
        receipt["nonce"] = target.nonce
        try session.guardPage()
        reply(["item": target.item, "start": start, "opened": automatic && !already, "receipt": receipt])
        previous = target
    }
}

let arguments = CommandLine.arguments
guard (5...74).contains(arguments.count), ["--manual", "--open-approved"].contains(arguments[1]),
      let seconds = Int(arguments[2]), (15...900).contains(seconds),
      arguments[3].range(of: #"^[a-f0-9]{64}$"#, options: .regularExpression) != nil else { exit(64) }
do {
    let session = try Session(seconds: TimeInterval(seconds))
    try watchFront(session) {
        try runBatch(session, mode: arguments[1], planID: arguments[3], tickets: Array(arguments.dropFirst(4)))
    }
} catch {
    reply(["error": (error as? Stop)?.code ?? "AX_STRUCTURE"])
}
#endif
#endif
