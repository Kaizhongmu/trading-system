import CryptoKit
import Foundation
import Darwin

// File access stays in the native process. Only the independently pinned display projection
// is ever passed to the review document. It is never a production snapshot.
struct ReviewPack {
    let text: String
    let until: Date

    static func read(at folder: URL, expected: String, batch: String, now: Date) -> ReviewPack? {
        guard expected.count == 64, !batch.isEmpty, folder.isFileURL else { return nil }
        let parent = open(folder.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        guard parent >= 0 else { return nil }
        defer { close(parent) }
        var attributes = stat()
        guard fstat(parent, &attributes) == 0, attributes.st_uid == getuid(),
              attributes.st_mode & 0o077 == 0 else { return nil }
        let fd = openat(parent, "review.json", O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC)
        guard fd >= 0 else { return nil }
        defer { close(fd) }
        guard fstat(fd, &attributes) == 0, attributes.st_uid == getuid(),
              attributes.st_mode & S_IFMT == S_IFREG, attributes.st_mode & 0o077 == 0,
              attributes.st_nlink == 1, attributes.st_size > 0 else { return nil }
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: false)
        guard let data = try? handle.readToEnd(), data.count == Int(attributes.st_size),
              SHA256.hash(data: data).map({ String(format: "%02x", $0) }).joined() == expected,
              let value = try? JSONSerialization.jsonObject(with: data) as? [String:Any],
              value["batch"] as? String == batch, value["purpose"] as? String == "candidate_review",
              let start = value["as_of"] as? String, let stop = value["valid_until"] as? String,
              let text = String(data: data, encoding: .utf8) else { return nil }
        let formatter = ISO8601DateFormatter()
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "America/New_York")!
        guard let from = formatter.date(from: start), let to = formatter.date(from: stop),
              from <= now, now < to, calendar.date(byAdding: .day, value: 21, to: from) == to
        else { return nil }
        return ReviewPack(text: text, until: to)
    }
}
