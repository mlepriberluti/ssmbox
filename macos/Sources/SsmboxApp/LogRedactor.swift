import Foundation

/// Thread-safe one-shot / boolean flag for cross-queue coordination.
public final class AtomicFlag {
    private let lock = NSLock()
    private var value: Bool = false

    public init(_ initial: Bool = false) {
        self.value = initial
    }

    public func setIfFalse() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        if value { return false }
        value = true
        return true
    }

    public var isSet: Bool {
        lock.lock()
        defer { lock.unlock() }
        return value
    }

    public func set(_ newValue: Bool) {
        lock.lock()
        value = newValue
        lock.unlock()
    }
}

/// Strips AWS credentials, bearer/SSO tokens, PEM keys, and sensitive values before logging.
public enum LogRedactor {
    private static let patterns: [(NSRegularExpression, String)] = {
        let specs: [(String, String)] = [
            (#"\b(ASIA|AKIA|AROA|AIDA)[0-9A-Z]{16}\b"#, "[REDACTED_AWS_KEY_ID]"),
            (
                #"(?i)(aws_secret_access_key|aws_session_token|aws_security_token|secretAccessKey|sessionToken|accessToken|refreshToken|clientSecret|id_token|password|token_value)\s*([=:])\s*["']?[^\s"',;}{]+["']?"#,
                "$1$2[REDACTED]"
            ),
            (#"(?i)(Authorization\s*:\s*Bearer\s+)[^\s]+"#, "$1[REDACTED]"),
            (#"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"#, "[REDACTED_PRIVATE_KEY]"),
            (#"\b[A-Za-z0-9+/=_-]{80,}\b"#, "[REDACTED_TOKEN]"),
        ]
        return specs.compactMap { pattern, replacement in
            guard let regex = try? NSRegularExpression(pattern: pattern, options: []) else {
                return nil
            }
            return (regex, replacement)
        }
    }()

    public static func redact(_ input: String) -> String {
        guard !input.isEmpty else { return input }
        var result = input
        for (regex, replacement) in patterns {
            let range = NSRange(result.startIndex..<result.endIndex, in: result)
            result = regex.stringByReplacingMatches(in: result, options: [], range: range, withTemplate: replacement)
        }
        return result
    }
}
