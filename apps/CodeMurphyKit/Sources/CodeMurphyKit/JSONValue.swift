import Foundation

/// JSON that keeps the order of the keys and the text of the numbers.
///
/// The panel proposes the edited `.codemurphy.json` as a pull request, so a round trip through a Swift dictionary would
/// reorder the file and hide the real change in the diff.
public enum JSONValue: Equatable, Sendable {
    case null
    case bool(Bool)
    case number(String)
    case string(String)
    case array([JSONValue])
    case object([Member])

    public struct Member: Equatable, Sendable {
        public var key: String
        public var value: JSONValue

        public init(_ key: String, _ value: JSONValue) {
            self.key = key
            self.value = value
        }
    }

    public struct ParseError: Error, Equatable {}

    public init(parsing data: Data) throws {
        var parser = Parser(bytes: Array(data))
        self = try parser.document()
    }

    public subscript(key: String) -> JSONValue? {
        get {
            guard case .object(let members) = self else { return nil }
            return members.last { $0.key == key }?.value
        }
        set {
            var members: [Member] = []
            if case .object(let current) = self { members = current }
            if let index = members.lastIndex(where: { $0.key == key }) {
                if let newValue { members[index].value = newValue } else { members.remove(at: index) }
            } else if let newValue {
                members.append(Member(key, newValue))
            }
            self = .object(members)
        }
    }

    public var string: String? { if case .string(let value) = self { value } else { nil } }
    public var int: Int? { if case .number(let text) = self { Int(text) } else { nil } }
    public var array: [JSONValue]? { if case .array(let value) = self { value } else { nil } }

    public func serialized() -> Data {
        var text = ""
        write(to: &text)
        return Data(text.utf8)
    }

    private func write(to text: inout String) {
        switch self {
        case .null: text += "null"
        case .bool(let value): text += value ? "true" : "false"
        case .number(let value): text += value
        case .string(let value): Self.quote(value, to: &text)
        case .array(let values):
            text += "["
            for (index, value) in values.enumerated() {
                if index > 0 { text += "," }
                value.write(to: &text)
            }
            text += "]"
        case .object(let members):
            text += "{"
            for (index, member) in members.enumerated() {
                if index > 0 { text += "," }
                Self.quote(member.key, to: &text)
                text += ":"
                member.value.write(to: &text)
            }
            text += "}"
        }
    }

    private static func quote(_ value: String, to text: inout String) {
        text += "\""
        for scalar in value.unicodeScalars {
            switch scalar {
            case "\"": text += "\\\""
            case "\\": text += "\\\\"
            case "\n": text += "\\n"
            case "\r": text += "\\r"
            case "\t": text += "\\t"
            case _ where scalar.value < 0x20:
                let hex = String(scalar.value, radix: 16)
                text += "\\u" + String(repeating: "0", count: 4 - hex.count) + hex
            default: text.unicodeScalars.append(scalar)
            }
        }
        text += "\""
    }

    private struct Parser {
        let bytes: [UInt8]
        var index = 0
        var depth = 0

        mutating func document() throws -> JSONValue {
            let value = try value()
            skipSpace()
            guard index == bytes.count else { throw ParseError() }
            return value
        }

        private mutating func skipSpace() {
            while index < bytes.count, [0x20, 0x0A, 0x0D, 0x09].contains(bytes[index]) { index += 1 }
        }

        private mutating func take(_ character: Character) -> Bool {
            skipSpace()
            guard index < bytes.count, bytes[index] == character.asciiValue else { return false }
            index += 1
            return true
        }

        private mutating func literal(_ word: String, _ value: JSONValue) throws -> JSONValue {
            let end = index + word.utf8.count
            guard end <= bytes.count, Array(word.utf8) == Array(bytes[index..<end]) else { throw ParseError() }
            index = end
            return value
        }

        private mutating func value() throws -> JSONValue {
            skipSpace()
            guard index < bytes.count, depth < 200 else { throw ParseError() }
            depth += 1
            defer { depth -= 1 }
            switch bytes[index] {
            case UInt8(ascii: "{"): return try object()
            case UInt8(ascii: "["): return try array()
            case UInt8(ascii: "\""): return .string(try string())
            case UInt8(ascii: "t"): return try literal("true", .bool(true))
            case UInt8(ascii: "f"): return try literal("false", .bool(false))
            case UInt8(ascii: "n"): return try literal("null", .null)
            default: return try number()
            }
        }

        private mutating func object() throws -> JSONValue {
            index += 1
            var members: [Member] = []
            if take("}") { return .object(members) }
            repeat {
                skipSpace()
                guard index < bytes.count, bytes[index] == UInt8(ascii: "\"") else { throw ParseError() }
                let key = try string()
                guard take(":") else { throw ParseError() }
                members.append(Member(key, try value()))
            } while take(",")
            guard take("}") else { throw ParseError() }
            return .object(members)
        }

        private mutating func array() throws -> JSONValue {
            index += 1
            var values: [JSONValue] = []
            if take("]") { return .array(values) }
            repeat { values.append(try value()) } while take(",")
            guard take("]") else { throw ParseError() }
            return .array(values)
        }

        private mutating func number() throws -> JSONValue {
            let start = index
            while index < bytes.count, "+-.eE0123456789".utf8.contains(bytes[index]) { index += 1 }
            let text = String(decoding: bytes[start..<index], as: UTF8.self)
            guard Double(text) != nil else { throw ParseError() }
            return .number(text)
        }

        /// Finds the end of the string and lets Foundation decode the escapes.
        private mutating func string() throws -> String {
            let start = index
            index += 1
            while index < bytes.count, bytes[index] != UInt8(ascii: "\"") {
                index += bytes[index] == UInt8(ascii: "\\") ? 2 : 1
            }
            guard index < bytes.count else { throw ParseError() }
            index += 1
            let raw = Array(bytes[start..<index])
            guard raw.contains(UInt8(ascii: "\\")) else {
                return String(decoding: raw.dropFirst().dropLast(), as: UTF8.self)
            }
            let wrapped = Data([UInt8(ascii: "[")] + raw + [UInt8(ascii: "]")])
            guard let decoded = try? JSONDecoder().decode([String].self, from: wrapped), let text = decoded.first else {
                throw ParseError()
            }
            return text
        }
    }
}
