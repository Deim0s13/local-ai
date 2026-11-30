// local-ai-calendar: print calendar events between two Unix times as JSON. Read-only.
// Built by scripts/build-calendar-helper.sh with an embedded Info.plist, so macOS
// shows a proper "allow Calendar access" prompt (plain python can't get one).
//   local-ai-calendar <start-epoch> <end-epoch>
//   local-ai-calendar --status
import EventKit
import Foundation

func fail(_ msg: String, _ code: Int32) -> Never {
    FileHandle.standardError.write((msg + "\n").data(using: .utf8)!)
    exit(code)
}

let args = CommandLine.arguments
let status = EKEventStore.authorizationStatus(for: .event)
if args.count > 1 && args[1] == "--status" {
    print(status.rawValue)
    exit(0)
}
guard args.count == 3, let s = Double(args[1]), let e = Double(args[2]) else {
    fail("usage: local-ai-calendar <start-epoch> <end-epoch>", 64)
}

var granted = false
let sem = DispatchSemaphore(value: 0)
let asker = EKEventStore()
if #available(macOS 14.0, *) {
    asker.requestFullAccessToEvents { ok, _ in granted = ok; sem.signal() }
} else {
    asker.requestAccess(to: .event) { ok, _ in granted = ok; sem.signal() }
}
if sem.wait(timeout: .now() + 120) == .timedOut { fail("timed out waiting for Calendar access", 3) }
if !granted { fail("denied (status \(status.rawValue))", 2) }

let store = EKEventStore()  // a fresh store sees the calendars after a new grant
let pred = store.predicateForEvents(withStart: Date(timeIntervalSince1970: s),
                                    end: Date(timeIntervalSince1970: e), calendars: nil)
var out: [[String: Any]] = []
for ev in store.events(matching: pred) {
    var me = -1
    for a in ev.attendees ?? [] where a.isCurrentUser { me = a.participantStatus.rawValue }
    out.append([
        "title": ev.title ?? "",
        "start": ev.startDate.timeIntervalSince1970,
        "end": ev.endDate.timeIntervalSince1970,
        "all_day": ev.isAllDay,
        "location": ev.location ?? "",
        "calendar": ev.calendar.title,
        "status": ev.status.rawValue,
        "me": me,
    ])
}
let data = try! JSONSerialization.data(withJSONObject: out)
FileHandle.standardOutput.write(data)
