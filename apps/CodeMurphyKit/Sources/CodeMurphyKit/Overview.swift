import Foundation

/// The numbers of the overview, computed the way the web panel does.
public struct Overview: Equatable, Sendable {
    public struct Day: Equatable, Sendable, Identifiable {
        public let date: Date
        public var ok = 0
        public var failed = 0
        public var other = 0
        public var id: Date { date }
    }

    public let total: Int
    public let successPercent: Int?
    public let medianSeconds: Double?
    public let days: [Day]

    public init(runs: [Run], days count: Int, now: Date = .now, calendar: Calendar = .current) {
        total = runs.count
        let ok = runs.filter { $0.state == .ok }
        let done = ok.count + runs.filter { $0.state == .failed }.count
        successPercent = done == 0 ? nil : Int((100 * Double(ok.count) / Double(done)).rounded())
        let sorted = ok.compactMap(\.seconds).sorted()
        medianSeconds = sorted.isEmpty ? nil : (sorted[(sorted.count - 1) / 2] + sorted[sorted.count / 2]) / 2

        let today = calendar.startOfDay(for: now)
        // The panel filters by date, so the first day is part of the period: 30 days make 31 bars.
        var buckets = (0...max(0, count)).reversed().compactMap { calendar.date(byAdding: .day, value: -$0, to: today) }.map { Day(date: $0) }
        let index = Dictionary(uniqueKeysWithValues: buckets.enumerated().map { ($1.date, $0) })
        for run in runs {
            guard let at = run.at, let position = index[calendar.startOfDay(for: at)] else { continue }
            switch run.state {
            case .ok: buckets[position].ok += 1
            case .failed: buckets[position].failed += 1
            default: buckets[position].other += 1
            }
        }
        days = buckets
    }
}
