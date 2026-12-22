// Closed local metadata only. No companies, scoring or original material.
import CryptoKit
import Foundation

@main
struct VerifyPack {
    static func main() throws {
        let fs = FileManager.default
        let folder = fs.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try fs.createDirectory(at: folder, withIntermediateDirectories: false,
                               attributes: [.posixPermissions: 0o700])
        defer { try? fs.removeItem(at: folder) }
        let file = folder.appendingPathComponent("review.json")
        let backup = folder.appendingPathComponent("other")
        let formatter = ISO8601DateFormatter()
        let start = "2024-03-01T09:30:00-05:00"
        let end = "2024-03-22T09:30:00-04:00" // daylight saving inside the three-week window
        let data = try JSONSerialization.data(withJSONObject: [
            "batch": "b", "purpose": "candidate_review", "as_of": start, "valid_until": end
        ])
        let hash = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
        let t0 = formatter.date(from: start)!, cutoff = formatter.date(from: end)!
        func read(_ time: Date, pin: String? = nil, id: String = "b") -> Bool {
            ReviewPack.read(at: folder, expected: pin ?? hash, batch: id, now: time) != nil
        }

        precondition(!read(t0))
        try data.write(to: file)
        try fs.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
        precondition(read(t0) && read(cutoff.addingTimeInterval(-0.001)))
        precondition(!read(t0.addingTimeInterval(-0.001)) && !read(cutoff))
        precondition(!read(t0, pin: "") && !read(t0, id: "other"))
        try fs.setAttributes([.posixPermissions: 0o640], ofItemAtPath: file.path)
        precondition(!read(t0))
        try fs.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
        try fs.setAttributes([.posixPermissions: 0o750], ofItemAtPath: folder.path)
        precondition(!read(t0))
        try fs.setAttributes([.posixPermissions: 0o700], ofItemAtPath: folder.path)
        try fs.linkItem(at: file, to: backup)
        precondition(!read(t0))
        try fs.removeItem(at: file)
        try fs.createSymbolicLink(at: file, withDestinationURL: backup)
        precondition(!read(t0))
        try fs.removeItem(at: file)
        try fs.moveItem(at: backup, to: file)
        precondition(read(t0))
        try (data + Data([10])).write(to: file)
        precondition(!read(t0))
        print("Native pack scope, protection, expiry and drift passed")
    }
}
