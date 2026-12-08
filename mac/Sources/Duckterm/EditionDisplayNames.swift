import Foundation

/// Bundle values are stamped from helpers/instance.py without importing duckterm.
/// The frozen fallback supports developer binaries and older app bundles.
enum EditionDisplayNames {
    static func name(_ id: String, metadata: [String: Any] = Bundle.main.infoDictionary ?? [:]) -> String {
        if let names = metadata["DucktermEditionNames"] as? [String: String],
           let name = names[id], !name.isEmpty { return name }
        return ["lite": "DuckTerm Lite", "code": "DuckTerm Code", "full": "DuckTerm Full"][id] ?? "DuckTerm"
    }
}
