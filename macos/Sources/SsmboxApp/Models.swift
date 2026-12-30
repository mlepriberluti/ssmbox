import Foundation

// MARK: - Enums & Preferences

public enum TerminalAppPreference: String, CaseIterable, Identifiable {
    case auto = "auto"
    case iterm = "iterm"
    case terminal = "terminal"
    case ghostty = "ghostty"
    case warp = "warp"
    case wezterm = "wezterm"
    case kitty = "kitty"
    case custom = "custom"

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .auto: return "Auto (iTerm2 if installed, else Terminal)"
        case .iterm: return "iTerm2"
        case .terminal: return "Terminal.app"
        case .ghostty: return "Ghostty"
        case .warp: return "Warp"
        case .wezterm: return "WezTerm"
        case .kitty: return "Kitty"
        case .custom: return "Custom command template"
        }
    }
}

public enum MenuBarDisplayStyle: String, CaseIterable, Identifiable {
    case iconOnly = "icon_only"
    case iconAndCounts = "icon_and_counts"

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .iconOnly: return "Icon only"
        case .iconAndCounts: return "Icon + active tunnels / sessions badge"
        }
    }
}

public enum PlatformFilter: String, CaseIterable, Identifiable {
    case all = "All"
    case linux = "Linux"
    case windows = "Windows"

    public var id: String { rawValue }
}

public enum PopoverTab: String, CaseIterable, Identifiable {
    case all = "All"
    case favorites = "Favorites"
    case recent = "Recent"
    case grid = "Grid"

    public var id: String { rawValue }
}

public enum ActiveOperation: Equatable {
    case idle
    case refreshingState
    case refreshingCache
    case refreshingSessions
    case terminatingSession(String)
    case loadingParams
    case runningDoctor
    case runningInit
    case mutatingState

    public var isBusy: Bool {
        self != .idle
    }

    public var description: String {
        switch self {
        case .idle: return ""
        case .refreshingState: return "Loading state…"
        case .refreshingCache: return "Refreshing EC2 cache…"
        case .refreshingSessions: return "Checking active SSM sessions…"
        case .terminatingSession(let sid): return "Terminating \(sid)…"
        case .loadingParams: return "Fetching Parameter Store…"
        case .runningDoctor: return "Running diagnostics…"
        case .runningInit: return "Saving configuration…"
        case .mutatingState: return "Updating…"
        }
    }
}

// MARK: - Instance & State Snapshot Models

public struct InstanceRecord: Identifiable, Codable, Hashable {
    public let id: String
    public let name: String
    public let ip: String
    public let instanceType: String
    public let state: String
    public let platform: String
    public let azName: String
    public let azId: String
    public let profile: String
    public let region: String
    public let tags: [String: String]
    public let launchTime: String?
    public let createTime: String?
    public let agentVersion: String?

    enum CodingKeys: String, CodingKey {
        case id
        case name
        case ip
        case instanceType = "instance_type"
        case state
        case platform
        case azName = "az_name"
        case azId = "az_id"
        case profile
        case region
        case tags
        case launchTime = "launch_time"
        case createTime = "create_time"
        case agentVersion = "agent_version"
    }

    public init(
        id: String,
        name: String,
        ip: String = "N/A",
        instanceType: String = "N/A",
        state: String = "running",
        platform: String = "Linux",
        azName: String = "N/A",
        azId: String = "N/A",
        profile: String = "",
        region: String = "",
        tags: [String: String] = [:],
        launchTime: String? = nil,
        createTime: String? = nil,
        agentVersion: String? = nil
    ) {
        self.id = id
        self.name = name
        self.ip = ip
        self.instanceType = instanceType
        self.state = state
        self.platform = platform
        self.azName = azName
        self.azId = azId
        self.profile = profile
        self.region = region
        self.tags = tags
        self.launchTime = launchTime
        self.createTime = createTime
        self.agentVersion = agentVersion
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decodeIfPresent(String.self, forKey: .id) ?? ""
        self.name = try c.decodeIfPresent(String.self, forKey: .name) ?? "N/A"
        self.ip = try c.decodeIfPresent(String.self, forKey: .ip) ?? "N/A"
        self.instanceType = try c.decodeIfPresent(String.self, forKey: .instanceType) ?? "N/A"
        self.state = try c.decodeIfPresent(String.self, forKey: .state) ?? "unknown"
        self.platform = try c.decodeIfPresent(String.self, forKey: .platform) ?? ""
        self.azName = try c.decodeIfPresent(String.self, forKey: .azName) ?? "N/A"
        self.azId = try c.decodeIfPresent(String.self, forKey: .azId) ?? "N/A"
        self.profile = try c.decodeIfPresent(String.self, forKey: .profile) ?? ""
        self.region = try c.decodeIfPresent(String.self, forKey: .region) ?? ""
        self.tags = try c.decodeIfPresent([String: String].self, forKey: .tags) ?? [:]
        self.launchTime = try c.decodeIfPresent(String.self, forKey: .launchTime)
        self.createTime = try c.decodeIfPresent(String.self, forKey: .createTime)
        self.agentVersion = try c.decodeIfPresent(String.self, forKey: .agentVersion)
    }

    public var displayName: String {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        return (trimmed.isEmpty || trimmed == "N/A") ? id : trimmed
    }

    public var isWindows: Bool {
        platform.lowercased().contains("windows")
    }

    public var isLinux: Bool {
        !isWindows
    }

    public var isRunning: Bool {
        state.lowercased() == "running"
    }

    /// Derive a short environment badge (PROD / STG / DEV / UAT / QA) from tags, name, or profile.
    public var environmentBadge: String? {
        for (k, v) in tags {
            let kl = k.lowercased()
            if kl == "env" || kl == "environment" || kl == "stage" {
                let vl = v.lowercased()
                if vl.contains("prod") || vl == "prd" { return "PROD" }
                if vl.contains("stag") || vl == "stg" { return "STG" }
                if vl.contains("uat") { return "UAT" }
                if vl.contains("qa") { return "QA" }
                if vl.contains("dev") { return "DEV" }
                if vl.contains("sandbox") || vl == "sbx" { return "SBX" }
            }
        }
        let combined = "\(profile) \(name)".lowercased()
        let tokens = combined.components(separatedBy: CharacterSet.alphanumerics.inverted)
        for token in tokens {
            switch token {
            case "prod", "prd", "production": return "PROD"
            case "stg", "stage", "staging": return "STG"
            case "uat": return "UAT"
            case "qa": return "QA"
            case "dev", "development": return "DEV"
            case "sbx", "sandbox": return "SBX"
            default: continue
            }
        }
        return nil
    }

    public var ssmCommand: String {
        var parts = ["aws", "ssm", "start-session", "--target", id]
        if !region.isEmpty { parts += ["--region", region] }
        if !profile.isEmpty { parts += ["--profile", profile] }
        return parts.joined(separator: " ")
    }

    public func withLocation(profile: String, region: String) -> InstanceRecord {
        InstanceRecord(
            id: id,
            name: name,
            ip: ip,
            instanceType: instanceType,
            state: state,
            platform: platform,
            azName: azName,
            azId: azId,
            profile: self.profile.isEmpty ? profile : self.profile,
            region: self.region.isEmpty ? region : self.region,
            tags: tags,
            launchTime: launchTime,
            createTime: createTime,
            agentVersion: agentVersion
        )
    }
}

public struct StoredInstanceEntry: Codable, Hashable, Identifiable {
    public let profile: String
    public let region: String
    public let instance: InstanceRecord
    public let timestamp: String?

    public var id: String { "\(profile)/\(region)/\(instance.id)" }

    public var resolvedInstance: InstanceRecord {
        instance.withLocation(profile: profile, region: region)
    }

    public init(profile: String, region: String, instance: InstanceRecord, timestamp: String? = nil) {
        self.profile = profile
        self.region = region
        self.instance = instance
        self.timestamp = timestamp
    }
}

public struct PortPreset: Codable, Hashable, Identifiable {
    public let name: String
    public let localPort: Int
    public let remotePort: Int
    public let remoteHost: String?

    public var id: String { name }

    enum CodingKeys: String, CodingKey {
        case name
        case localPort = "local_port"
        case remotePort = "remote_port"
        case remoteHost = "remote_host"
    }

    public init(name: String, localPort: Int, remotePort: Int, remoteHost: String? = nil) {
        self.name = name
        self.localPort = localPort
        self.remotePort = remotePort
        self.remoteHost = remoteHost
    }

    public var remoteSpec: String {
        if let host = remoteHost, !host.isEmpty {
            return "\(host):\(remotePort)"
        }
        return "\(remotePort)"
    }

    public var summary: String {
        "localhost:\(localPort) → \(remoteSpec)"
    }
}

public struct LastGridInfo: Codable, Equatable {
    public let instances: [InstanceRecord]
    public let terminals: Int?

    public init(instances: [InstanceRecord], terminals: Int? = nil) {
        self.instances = instances
        self.terminals = terminals
    }
}

public struct CacheSummary: Codable, Equatable {
    public let exists: Bool
    public let path: String
    public let count: Int
    public let age: String
    public let valid: Bool
    public let lastUpdated: String?

    enum CodingKeys: String, CodingKey {
        case exists
        case path
        case count
        case age
        case valid
        case lastUpdated = "last_updated"
    }

    public init(
        exists: Bool = false,
        path: String = "",
        count: Int = 0,
        age: String = "never",
        valid: Bool = false,
        lastUpdated: String? = nil
    ) {
        self.exists = exists
        self.path = path
        self.count = count
        self.age = age
        self.valid = valid
        self.lastUpdated = lastUpdated
    }
}

public struct AppStateSnapshot: Codable, Equatable {
    public let version: String
    public let configExists: Bool
    public let configPath: String
    public let stateDir: String
    public let profiles: [String]
    public let availableAwsProfiles: [String]
    public let regions: [String]
    public let defaultProfile: String
    public let defaultRegion: String
    public let cacheExpiryDays: Int
    public let cache: CacheSummary
    public let favorites: [StoredInstanceEntry]
    public let recent: [StoredInstanceEntry]
    public let presets: [PortPreset]
    public let lastGrid: LastGridInfo?
    public let instances: [InstanceRecord]

    enum CodingKeys: String, CodingKey {
        case version
        case configExists = "config_exists"
        case configPath = "config_path"
        case stateDir = "state_dir"
        case profiles
        case availableAwsProfiles = "available_aws_profiles"
        case regions
        case defaultProfile = "default_profile"
        case defaultRegion = "default_region"
        case cacheExpiryDays = "cache_expiry_days"
        case cache
        case favorites
        case recent
        case presets
        case lastGrid = "last_grid"
        case instances
    }

    public init(
        version: String = "",
        configExists: Bool = false,
        configPath: String = "",
        stateDir: String = "",
        profiles: [String] = [],
        availableAwsProfiles: [String] = [],
        regions: [String] = [],
        defaultProfile: String = "",
        defaultRegion: String = "us-east-1",
        cacheExpiryDays: Int = 14,
        cache: CacheSummary = CacheSummary(),
        favorites: [StoredInstanceEntry] = [],
        recent: [StoredInstanceEntry] = [],
        presets: [PortPreset] = [],
        lastGrid: LastGridInfo? = nil,
        instances: [InstanceRecord] = []
    ) {
        self.version = version
        self.configExists = configExists
        self.configPath = configPath
        self.stateDir = stateDir
        self.profiles = profiles
        self.availableAwsProfiles = availableAwsProfiles
        self.regions = regions
        self.defaultProfile = defaultProfile
        self.defaultRegion = defaultRegion
        self.cacheExpiryDays = cacheExpiryDays
        self.cache = cache
        self.favorites = favorites
        self.recent = recent
        self.presets = presets
        self.lastGrid = lastGrid
        self.instances = instances
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.version = try c.decodeIfPresent(String.self, forKey: .version) ?? ""
        self.configExists = try c.decodeIfPresent(Bool.self, forKey: .configExists) ?? false
        self.configPath = try c.decodeIfPresent(String.self, forKey: .configPath) ?? ""
        self.stateDir = try c.decodeIfPresent(String.self, forKey: .stateDir) ?? ""
        self.profiles = try c.decodeIfPresent([String].self, forKey: .profiles) ?? []
        self.availableAwsProfiles = try c.decodeIfPresent([String].self, forKey: .availableAwsProfiles) ?? []
        self.regions = try c.decodeIfPresent([String].self, forKey: .regions) ?? []
        self.defaultProfile = try c.decodeIfPresent(String.self, forKey: .defaultProfile) ?? ""
        self.defaultRegion = try c.decodeIfPresent(String.self, forKey: .defaultRegion) ?? "us-east-1"
        self.cacheExpiryDays = try c.decodeIfPresent(Int.self, forKey: .cacheExpiryDays) ?? 14
        self.cache = try c.decodeIfPresent(CacheSummary.self, forKey: .cache) ?? CacheSummary()
        self.favorites = try c.decodeIfPresent([StoredInstanceEntry].self, forKey: .favorites) ?? []
        self.recent = try c.decodeIfPresent([StoredInstanceEntry].self, forKey: .recent) ?? []
        self.presets = try c.decodeIfPresent([PortPreset].self, forKey: .presets) ?? []
        self.lastGrid = try c.decodeIfPresent(LastGridInfo.self, forKey: .lastGrid)
        self.instances = try c.decodeIfPresent([InstanceRecord].self, forKey: .instances) ?? []
    }

    public static let empty = AppStateSnapshot()

    public var favoriteIDs: Set<String> {
        Set(favorites.map(\.instance.id))
    }

    /// Distinct profile names present in config or cached instances.
    public var allKnownProfiles: [String] {
        var ordered: [String] = []
        var seen: Set<String> = []
        for p in profiles where !p.isEmpty && seen.insert(p).inserted {
            ordered.append(p)
        }
        for inst in instances where !inst.profile.isEmpty && seen.insert(inst.profile).inserted {
            ordered.append(inst.profile)
        }
        return ordered
    }
}

// MARK: - Sessions, Parameters, Doctor, Managed Tunnels

public struct ActiveSessionRecord: Codable, Hashable, Identifiable {
    public let sessionId: String
    public let target: String
    public let targetName: String
    public let profile: String
    public let region: String
    public let status: String
    public let owner: String
    public let documentName: String
    public let startDate: String
    public let details: String?

    public var id: String { sessionId }

    enum CodingKeys: String, CodingKey {
        case sessionId = "session_id"
        case target
        case targetName = "target_name"
        case profile
        case region
        case status
        case owner
        case documentName = "document_name"
        case startDate = "start_date"
        case details
    }

    public var shortOwner: String {
        if owner.contains("/") {
            return String(owner.split(separator: "/").last ?? Substring(owner))
        }
        return owner
    }

    public var displayTarget: String {
        targetName.isEmpty ? target : "\(targetName) (\(target))"
    }
}

public struct ParameterRecord: Codable, Hashable, Identifiable {
    public let name: String
    public let type: String
    public let value: String
    public let version: Int
    public let arn: String?
    public let lastModifiedDate: String?

    public var id: String { name }

    enum CodingKeys: String, CodingKey {
        case name
        case type
        case value
        case version
        case arn
        case lastModifiedDate = "last_modified_date"
    }

    public var isSecret: Bool {
        type.lowercased() == "securestring"
    }
}

public struct DoctorCheck: Codable, Equatable, Identifiable {
    public let name: String
    public let ok: Bool
    public let fatal: Bool
    public let detail: String

    public var id: String { "\(name)::\(detail)" }

    public init(name: String, ok: Bool, fatal: Bool = true, detail: String) {
        self.name = name
        self.ok = ok
        self.fatal = fatal
        self.detail = detail
    }
}

public struct DoctorReport: Codable, Equatable {
    public let ok: Bool
    public let checks: [DoctorCheck]

    public init(ok: Bool, checks: [DoctorCheck]) {
        self.ok = ok
        self.checks = checks
    }
}

public enum TunnelStatus: Equatable {
    case starting
    case running
    case stopped
    case failed(String)

    public var isActive: Bool {
        switch self {
        case .starting, .running: return true
        case .stopped, .failed: return false
        }
    }

    public var label: String {
        switch self {
        case .starting: return "Starting"
        case .running: return "Active"
        case .stopped: return "Stopped"
        case .failed(let msg): return msg.isEmpty ? "Failed" : "Failed: \(msg)"
        }
    }
}

public struct ManagedTunnel: Identifiable, Equatable {
    public let id: UUID
    public let instanceId: String
    public let instanceName: String
    public let profile: String
    public let region: String
    public let localPort: Int
    public let remotePort: Int
    public let remoteHost: String?
    public let presetName: String?
    public let startedAt: Date
    public var pid: Int32?
    public var status: TunnelStatus

    public init(
        id: UUID = UUID(),
        instanceId: String,
        instanceName: String,
        profile: String,
        region: String,
        localPort: Int,
        remotePort: Int,
        remoteHost: String? = nil,
        presetName: String? = nil,
        startedAt: Date = Date(),
        pid: Int32? = nil,
        status: TunnelStatus = .starting
    ) {
        self.id = id
        self.instanceId = instanceId
        self.instanceName = instanceName
        self.profile = profile
        self.region = region
        self.localPort = localPort
        self.remotePort = remotePort
        self.remoteHost = remoteHost
        self.presetName = presetName
        self.startedAt = startedAt
        self.pid = pid
        self.status = status
    }

    public var localEndpoint: String { "localhost:\(localPort)" }

    public var remoteEndpoint: String {
        if let host = remoteHost, !host.isEmpty {
            return "\(host):\(remotePort)"
        }
        return "\(instanceName):\(remotePort)"
    }
}

// MARK: - Fast Filter & Search Engine (2,500+ instances)

public struct InstanceFilterResult {
    public let visible: [InstanceRecord]
    public let totalMatches: Int
    public let truncated: Bool
}

public enum InstanceFilterEngine {
    /// Pre-build a search string once per instance for sub-millisecond multi-token matching.
    public static func matches(_ inst: InstanceRecord, queryTokens: [String]) -> Bool {
        guard !queryTokens.isEmpty else { return true }
        let nameL = inst.name.lowercased()
        let idL = inst.id.lowercased()
        let ipL = inst.ip.lowercased()
        let profL = inst.profile.lowercased()
        let regL = inst.region.lowercased()
        let typeL = inst.instanceType.lowercased()

        for token in queryTokens {
            if nameL.contains(token)
                || idL.contains(token)
                || ipL.contains(token)
                || profL.contains(token)
                || regL.contains(token)
                || typeL.contains(token)
            {
                continue
            }
            // Check tags only if primary fields didn't match this token.
            var matchedTag = false
            for (k, v) in inst.tags {
                if k.lowercased().contains(token) || v.lowercased().contains(token) {
                    matchedTag = true
                    break
                }
            }
            if !matchedTag { return false }
        }
        return true
    }

    /// Filter, rank, and cap visible rows so 2,500+ host fleets render in <10ms.
    public static func filter(
        instances: [InstanceRecord],
        query: String,
        profileFilter: String?,
        platformFilter: PlatformFilter,
        favoriteIDs: Set<String> = [],
        maxVisible: Int = 50
    ) -> InstanceFilterResult {
        let tokens = query
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
            .split(whereSeparator: { $0.isWhitespace })
            .map(String.init)

        var matched: [InstanceRecord] = []
        matched.reserveCapacity(min(instances.count, 128))

        for inst in instances {
            if let pf = profileFilter, !pf.isEmpty, pf != "__ALL__", inst.profile != pf {
                continue
            }
            switch platformFilter {
            case .all: break
            case .linux: if !inst.isLinux { continue }
            case .windows: if !inst.isWindows { continue }
            }
            if matches(inst, queryTokens: tokens) {
                matched.append(inst)
            }
        }

        // Rank: exact/prefix name matches first when searching, then favorites, then running, then alphabetical.
        let primaryQuery = tokens.first ?? ""
        matched.sort { lhs, rhs in
            if !primaryQuery.isEmpty {
                let lExact = lhs.name.lowercased() == primaryQuery || lhs.id.lowercased() == primaryQuery
                let rExact = rhs.name.lowercased() == primaryQuery || rhs.id.lowercased() == primaryQuery
                if lExact != rExact { return lExact }

                let lPrefix = lhs.name.lowercased().hasPrefix(primaryQuery)
                let rPrefix = rhs.name.lowercased().hasPrefix(primaryQuery)
                if lPrefix != rPrefix { return lPrefix }
            }
            let lFav = favoriteIDs.contains(lhs.id)
            let rFav = favoriteIDs.contains(rhs.id)
            if lFav != rFav { return lFav }

            if lhs.isRunning != rhs.isRunning { return lhs.isRunning }

            let nameCmp = lhs.displayName.localizedCaseInsensitiveCompare(rhs.displayName)
            if nameCmp != .orderedSame { return nameCmp == .orderedAscending }
            return lhs.id < rhs.id
        }

        let total = matched.count
        if maxVisible > 0 && total > maxVisible {
            return InstanceFilterResult(
                visible: Array(matched.prefix(maxVisible)),
                totalMatches: total,
                truncated: true
            )
        }
        return InstanceFilterResult(visible: matched, totalMatches: total, truncated: false)
    }
}
