import SwiftUI
import AppKit

struct Item: Codable, Identifiable {
    let id: Int, title: String, category: String, is_active: Bool, points: Int
    let description: String?, classification_method: String?
    let routine: Routine?, progress: PeriodProgress?, labels: [String]
    let is_recurring: Bool?, recurrence_pattern: String?
    let suggestions: [SuggestionLabel]?
}
struct SuggestionLabel: Codable { let label: String, confidence: Double? }
struct Suggestion: Decodable, Hashable {
    let category: String, path: [String], label: String, confidence: Double, tag_id: Int?
    var short: String { path.suffix(2).joined(separator: " → ") }
}
struct Preview: Decodable {
    let method: String, auto: Bool, gate: Double, suggestions: [Suggestion]
    let abstain_reason: String?
}
func percent(_ value: Double?) -> String { "\(Int(((value ?? 0) * 100).rounded()))%" }
struct Routine: Codable {
    let kind: String, count: Int, timezone: String
    var label: String { kind == "weekly" ? "\(count) days/week" : (count == 1 ? "Daily" : "Every \(count) days") }
}
struct PeriodProgress: Codable { let done: Int, target: Int, can_check_in: Bool }
struct TagOption: Decodable, Identifiable { let id: Int, label: String }
struct CheckIn: Decodable { let period_start: String?, target: Int?, tag_paths: [[String]]? }
struct HistoryEvent: Decodable, Identifiable {
    let id: Int, title: String, day: String, points: Int?, notes: String?, check_in: CheckIn?
}
struct Branch: Codable, Identifiable {
    let id: String, title: String, children: [Branch]?, points: Int?
}
struct Job: Codable, Identifiable {
    var id: String { name }
    let name: String, domain: String, enabled: Bool, status: String?
}
struct ClassificationReport: Decodable {
    var day: String?, state: String?, classified: Int?, pending: Int?, calls: Int?, errors: Int?
}
struct ClassifierSettings: Decodable {
    var mode: String, endpoint: String, model: String, limit: Int, daily: Bool, hasKey: Bool
    var currentState: String, idealState: String, shareContext: Bool, nlpReady: Bool
    var report: ClassificationReport
    var max_calls_per_pass: Int?
    var share_growth_context: Bool?
    var canonical_mode: String?

    var resolvedMode: String {
        let raw = (canonical_mode ?? mode).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        switch raw {
        case "offline", "local": return "local"
        case "compatible", "hybrid": return "hybrid"
        default: return raw
        }
    }
    var resolvedLimit: Int { max_calls_per_pass ?? limit }
    var resolvedShareContext: Bool { share_growth_context ?? shareContext }
}
private struct WatchRevision: Decodable { let revision: Int }
struct Snapshot: Decodable {
    var revision: Int?
    var classifier: ClassifierSettings?

    var running = false, autoStart = true
    var domains = [String](), jobs = [Job]()
    var tasks: [Item]?, tree: [Branch]?, history: [HistoryEvent]?, tag_options: [TagOption]?
}

@MainActor final class Store: ObservableObject {
    @Published var data = Snapshot()
    @Published var busy = false
    @Published var error = ""
    private func rpc<T: Decodable & Sendable>(_ action: String, _ values: [String: Any], as: T.Type) async throws -> T {
        let body = try JSONSerialization.data(withJSONObject: values)
        let root = Bundle.main.object(forInfoDictionaryKey: "OmniCheckout") as! String
        return try await Task.detached {
            let proc = Process(), out = Pipe(), input = Pipe()
            proc.executableURL = URL(fileURLWithPath: root + "/.omni-local/api/bin/python")
            proc.arguments = [root + "/scripts/desktop.py", action]
            proc.environment = ["HOME": NSHomeDirectory(), "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"]
            proc.standardInput = input
            proc.standardOutput = out
            try proc.run()
            try input.fileHandleForWriting.write(contentsOf: body)
            try input.fileHandleForWriting.close()
            let bytes = out.fileHandleForReading.readDataToEndOfFile()
            proc.waitUntilExit()
            if proc.terminationStatus != 0 {
                let detail = (try? JSONDecoder().decode([String:String].self, from: bytes))?["error"]
                throw NSError(domain: "Omni", code: 1, userInfo: [NSLocalizedDescriptionKey: detail ?? "Could not reach this Omni installation."])
            }
            return try JSONDecoder().decode(T.self, from: bytes)
        }.value
    }

    func watch() async {
        while !Task.isCancelled, let revision = data.revision {
            do {
                let next = try await rpc("watch", ["revision": revision], as: WatchRevision.self)
                try Task.checkCancellation()
                if next.revision != revision {
                    while busy { try await Task.sleep(nanoseconds: 100_000_000) }
                    try Task.checkCancellation()
                    if data.revision == revision {
                        request("tasks")
                        while busy { try await Task.sleep(nanoseconds: 100_000_000) }
                        if data.revision == revision { try await Task.sleep(nanoseconds: 2_000_000_000) }
                    }
                }
            } catch {
                try? await Task.sleep(nanoseconds: 2_000_000_000)
            }
        }
    }

    /// Read-only: what automatic tagging would do for a draft. Never touches `busy` or `data`.
    func preview(title: String, description: String) async -> Preview? {
        try? await rpc("preview", ["title": title, "description": description], as: Preview.self)
    }

    func request(_ action: String, _ values: [String: Any] = [:], then: (() -> Void)? = nil) {
        guard !busy else { return }
        busy = true
        error = ""
        Task {
            do {
                data = try await rpc(action, values, as: Snapshot.self)
                then?()
            } catch { self.error = error.localizedDescription }
            busy = false
        }
    }
}

struct TreeRow: View {
    let node: Branch
    var body: some View {
        Label {
            HStack {
                Text(node.title)
                Spacer()
                if let points = node.points { Text("\(points) pts").foregroundStyle(.secondary) }
            }
        } icon: {
            Image(systemName: node.children == nil ? "leaf" : "point.3.connected.trianglepath.dotted")
                .foregroundStyle(.green)
        }
    }
}

/// Wraps its children onto as many rows as the width needs.
struct FlowLayout: Layout {
    var spacing: CGFloat = 6
    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? .infinity
        var x: CGFloat = 0, y: CGFloat = 0, row: CGFloat = 0, widest: CGFloat = 0
        for view in subviews {
            let size = view.sizeThatFits(.unspecified)
            if x > 0 && x + size.width > width { x = 0; y += row + spacing; row = 0 }
            x += size.width + spacing
            row = max(row, size.height)
            widest = max(widest, x - spacing)
        }
        return CGSize(width: min(widest, width), height: y + row)
    }
    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX, y = bounds.minY, row: CGFloat = 0
        for view in subviews {
            let size = view.sizeThatFits(.unspecified)
            if x > bounds.minX && x + size.width > bounds.maxX { x = bounds.minX; y += row + spacing; row = 0 }
            view.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(size))
            x += size.width + spacing
            row = max(row, size.height)
        }
    }
}

struct Chip: View {
    let text: String
    var detail: String? = nil
    var systemImage: String? = nil
    let selected: Bool
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            HStack(spacing: 5) {
                if let systemImage { Image(systemName: systemImage) }
                Text(text).lineLimit(1)
                if let detail { Text(detail).foregroundStyle(.secondary).monospacedDigit() }
            }
            .font(.callout).padding(.horizontal, 10).padding(.vertical, 5)
            .background(RoundedRectangle(cornerRadius: 7).fill(selected ? Color.accentColor.opacity(0.16) : Color.clear))
            .overlay(RoundedRectangle(cornerRadius: 7).strokeBorder(selected ? Color.accentColor : Color.secondary.opacity(0.35)))
            .contentShape(Rectangle())
        }.buttonStyle(.plain)
    }
}

struct TagPicker: View {
    let options: [TagOption]
    let pick: (TagOption) -> Void
    @State private var query = ""
    var matches: [TagOption] {
        let words = query.lowercased().split(separator: " ")
        return words.isEmpty ? options : options.filter { option in words.allSatisfy { option.label.lowercased().contains($0) } }
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            TextField("Search the Soul Tree", text: $query).textFieldStyle(.roundedBorder)
            if matches.isEmpty {
                Text("No tag matches \u{201C}\(query)\u{201D}.").foregroundStyle(.secondary).frame(maxWidth: .infinity, minHeight: 60)
            } else {
                List(matches) { option in
                    Button(option.label) { pick(option) }.buttonStyle(.plain)
                }.listStyle(.plain)
            }
        }.padding(12).frame(width: 400, height: 320)
    }
}

enum TagChoice: Hashable { case keep, automatic, suggested(Suggestion), tag(Int) }

struct TaskEditor: View {
    @ObservedObject var store: Store
    var task: Item?
    @Environment(\.dismiss) var dismiss
    @State private var title: String
    @State private var context: String
    @State private var showContext: Bool
    @State private var kind: String
    @State private var count: Int
    @State private var choice: TagChoice
    @State private var preview: Preview?
    @State private var previewing = false
    @State private var picking = false
    let zone: String

    init(store: Store, task: Item?) {
        self.store = store
        self.task = task
        _title = State(initialValue:task?.title ?? "")
        _context = State(initialValue:task?.description ?? "")
        _showContext = State(initialValue:!(task?.description ?? "").isEmpty)
        let kind = task?.routine?.kind ?? (task?.is_recurring == true ? "legacy" : "once")
        _kind = State(initialValue:kind == "interval" && task?.routine?.count == 1 ? "daily" : kind)
        _count = State(initialValue:task?.routine?.count ?? 1)
        _choice = State(initialValue:task == nil ? .automatic : .keep)
        zone = task?.routine?.timezone ?? TimeZone.current.identifier
    }

    var trimmed: String { title.trimmingCharacters(in:.whitespacesAndNewlines) }
    /// Chips to confirm. A catalog match tags itself on save, so it is reported, not offered.
    var suggestions: [Suggestion] {
        guard let preview, !["empty", "catalog"].contains(preview.method) else { return [] }
        return preview.suggestions
    }

    var status: (String, String, Color) {
        switch choice {
        case .keep:
            return ("tag", task?.labels.isEmpty == false ? "Keeps \(task!.labels.joined(separator: ", "))." : "Keeps the current classification.", .secondary)
        case .suggested(let pick):
            return ("checkmark.circle", "You're confirming \(pick.label). Atma learns from this.", .green)
        case .tag(let id):
            let label = store.data.tag_options?.first { $0.id == id }?.label ?? "your tag"
            return ("hand.point.up.left", "Tagged with \(label).", .secondary)
        case .automatic:
            if trimmed.isEmpty { return ("sparkles", "Suggestions appear as you type.", .secondary) }
            guard let preview else { return ("sparkles", "Looking for a match…", .secondary) }
            if preview.auto, let first = preview.suggestions.first {
                return ("checkmark.circle", "Will be tagged \(first.label).", .green)
            }
            if let first = suggestions.first {
                return ("questionmark.circle", "Best match is \(percent(first.confidence)), and automatic tagging needs \(percent(preview.gate)). Pick a suggestion to confirm it, or leave it for the daily pass.", .orange)
            }
            if preview.abstain_reason == "question" {
                return ("questionmark.circle", "Questions wait for you. Phrase it as an action, or choose a tag.", .orange)
            }
            return ("questionmark.circle", "No match yet. Add an intended outcome, or choose a tag.", .orange)
        }
    }

    func save() {
        guard !trimmed.isEmpty, !store.busy else { return }
        var values: [String:Any] = ["title":trimmed,"description":context]
        if let task { values["id"] = task.id }
        switch choice {
        case .keep: break
        case .automatic: values["tag_id"] = NSNull()
        case .tag(let id): values["tag_id"] = id
        case .suggested(let pick):
            if let id = pick.tag_id { values["tag_id"] = id } else { values["tag_path"] = ["category": pick.category, "path": pick.path] as [String: Any] }
        }
        if ["daily","weekly","interval"].contains(kind) {
            values["routine"] = ["kind":kind == "daily" ? "interval" : kind,"count":kind == "daily" ? 1 : count,"timezone":zone] as [String:Any]
        } else if kind == "once" && task?.is_recurring == true { values["routine"] = NSNull() }
        store.request(task == nil ? "add" : "edit",values) { dismiss() }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(task == nil ? "New task" : "Edit task").font(.title2.weight(.semibold))

            VStack(alignment: .leading, spacing: 8) {
                TextField("Activity", text: $title, prompt: Text("Practice katakana for 20 minutes"))
                    .textFieldStyle(.roundedBorder).font(.title3).onSubmit(save)
                if showContext {
                    TextField("Intended outcome", text: $context, prompt: Text("Read hiragana signs without help"), axis: .vertical)
                        .textFieldStyle(.roundedBorder).lineLimit(2...4)
                } else {
                    Button { showContext = true } label: { Label("Add intended outcome (helps tagging)", systemImage: "plus.circle") }
                        .buttonStyle(.link).font(.callout)
                }
            }

            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 6) {
                    Text("Soul Tree tag").font(.headline)
                    if previewing { ProgressView().controlSize(.small) }
                }
                FlowLayout {
                    if task != nil { Chip(text: "Keep current", selected: choice == .keep) { choice = .keep } }
                    Chip(text: "Automatic", systemImage: "sparkles", selected: choice == .automatic) { choice = .automatic }
                    ForEach(suggestions, id: \.self) { item in
                        Chip(text: item.short, detail: percent(item.confidence), selected: choice == .suggested(item)) { choice = .suggested(item) }
                            .help(item.label)
                    }
                    Chip(text: { if case .tag(let id) = choice { return store.data.tag_options?.first { $0.id == id }?.label ?? "Chosen tag" }; return "Choose…" }(),
                         systemImage: "magnifyingglass", selected: { if case .tag = choice { return true }; return false }()) { picking = true }
                        .popover(isPresented: $picking, arrowEdge: .bottom) {
                            TagPicker(options: store.data.tag_options ?? []) { option in choice = .tag(option.id); picking = false }
                        }
                }
                let (icon, message, tint) = status
                Label(message, systemImage: icon).font(.caption).foregroundStyle(tint).fixedSize(horizontal: false, vertical: true)
            }

            VStack(alignment: .leading, spacing: 8) {
                Text("Schedule").font(.headline)
                Picker("Schedule",selection:$kind) {
                    Text("Once").tag("once")
                    Text("Daily").tag("daily")
                    Text("Every N days").tag("interval")
                    Text("Days per week").tag("weekly")
                    if task?.is_recurring == true && task?.routine == nil {
                        Text(task?.recurrence_pattern ?? "Existing schedule").tag("legacy")
                    }
                }.pickerStyle(.segmented).labelsHidden()
                .onChange(of:kind) { if $0 == "weekly" { count = min(7,count) } }
                if kind == "weekly" {
                    Stepper("\(count) distinct days per week",value:$count,in:1...7)
                } else if kind == "interval" {
                    Stepper(count == 1 ? "Every day" : "Once every \(count) days",value:$count,in:1...365)
                }
                if ["daily","weekly","interval"].contains(kind) {
                    Text("10 points per check-in · \(zone)").font(.caption).foregroundStyle(.secondary)
                }
            }

            if !store.error.isEmpty { Text(store.error).foregroundStyle(.red).textSelection(.enabled) }
            HStack {
                Text("Return saves · Esc cancels").font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction)
                Button(task == nil ? "Add task" : "Save", action: save)
                    .keyboardShortcut(.defaultAction).buttonStyle(.borderedProminent)
                    .disabled(store.busy || trimmed.isEmpty)
            }
        }
        .padding(24).frame(width: 540)
        .task(id: "\(trimmed)\u{1}\(context)") {
            guard !trimmed.isEmpty else { preview = nil; return }
            try? await Task.sleep(nanoseconds: 450_000_000)
            if Task.isCancelled { return }
            previewing = true
            let next = await store.preview(title: trimmed, description: context)
            previewing = false
            if Task.isCancelled { return }
            preview = next
            if case .suggested(let pick) = choice, !(next?.suggestions.contains(pick) ?? false) { choice = .automatic }
        }
    }
}

struct TaskClassification: View {
    @ObservedObject var store: Store
    let task: Item

    var body: some View {
        if task.labels.isEmpty, let options = task.suggestions, let first = options.first {
            HStack(spacing: 6) {
                Label("Suggested: \(first.label) · \(percent(first.confidence))", systemImage: "sparkles")
                    .font(.caption).foregroundStyle(.orange)
                Menu {
                    ForEach(Array(options.enumerated()), id: \.offset) { index, option in
                        Button("\(option.label) · \(percent(option.confidence))") {
                            store.request("accept", ["id": task.id, "index": index])
                        }
                    }
                } label: { Text("Accept") } primaryAction: {
                    store.request("accept", ["id": task.id, "index": 0])
                }.menuStyle(.borderlessButton).fixedSize().font(.caption)
                .help(options.count > 1 ? "Accept the first suggestion, or open the menu for the others" : "Tag this task with the suggestion")
            }
        } else {
            Text(task.labels.isEmpty ? (task.classification_method == "needs_context" ? "Needs context" : task.category.capitalized) : task.labels.joined(separator:", "))
                .font(.caption).foregroundStyle(.secondary)
        }
    }
}

struct ClosedTaskRow: View {
    @ObservedObject var store: Store
    let task: Item
    @State private var picking = false
    @State private var confirming = false

    var body: some View {
        HStack {
            VStack(alignment: .leading) {
                Text(task.title)
                TaskClassification(store: store, task: task)
            }
            Spacer()
            Menu("Change tag") {
                Button("Choose tag…") { picking = true }
                if task.category != "errand" {
                    Button("Suggest again…") { confirming = true }
                    if !task.labels.isEmpty || task.suggestions?.isEmpty == false {
                        Button("Clear tag", role: .destructive) {
                            store.request("reclassify", ["id": task.id, "action": "clear"])
                        }
                    }
                }
            }
            .fixedSize()
            .popover(isPresented: $picking) {
                TagPicker(options: store.data.tag_options ?? []) { option in
                    picking = false
                    store.request("reclassify", ["id": task.id, "action": "set", "tag_id": option.id])
                }
            }
            .confirmationDialog("Ask Odin to suggest another tag?", isPresented: $confirming, titleVisibility: .visible) {
                Button("Suggest again") {
                    store.request("reclassify", ["id": task.id, "action": "resuggest"])
                }
            } message: {
                Text("This replaces the current classification. If the suggestion needs confirmation, the task contributes no Soul Tree points until you choose a tag.")
            }
        }
    }
}

struct AtmaView: View {
    @ObservedObject var store: Store
    @State private var section = "Tasks"
    @State private var editing = false
    @State private var edited: Item?
    @State private var checking: Item?
    @State private var note = ""
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Picker("View", selection: $section) {
                ForEach(["Tasks","History","Soul Tree"],id: \.self) { Text($0) }
            }.pickerStyle(.segmented).labelsHidden()
            if !store.data.running {
                Text("Omni is stopped.").font(.title2)
                Button("Start Omni") { store.request("startAtma") }
                Spacer()
            } else if section == "Soul Tree" {
                List(store.data.tree ?? [],children: \.children) { TreeRow(node:$0) }
            } else if section == "History" {
                List {
                    ForEach(store.data.history ?? []) { event in
                        VStack(alignment:.leading) {
                            Text(event.title)
                            Text("\(event.day) · \(event.points ?? 0) pts").font(.caption)
                            if let start = event.check_in?.period_start, let target = event.check_in?.target {
                                Text("Period starting \(start) · target \(target) · self-reported").font(.caption)
                            }
                            if let paths = event.check_in?.tag_paths, !paths.isEmpty {
                                Text(paths.map { $0.joined(separator:" → ") }.joined(separator:", ")).font(.caption)
                            }
                            if let notes = event.notes, !notes.isEmpty { Text(notes).font(.caption) }
                        }
                    }
                    let archived = (store.data.tasks ?? []).filter { !$0.is_active }
                    if !archived.isEmpty {
                        Section("Closed tasks") {
                            ForEach(archived) { task in ClosedTaskRow(store: store, task: task) }
                        }
                    }
                }
            } else {
                Button { edited=nil; editing=true } label: { Label("New task", systemImage: "plus") }
                    .buttonStyle(.borderedProminent).keyboardShortcut("n")
                List((store.data.tasks ?? []).filter { $0.is_active }) { task in
                    HStack {
                        VStack(alignment:.leading) {
                            Text(task.title)
                            TaskClassification(store: store, task: task)
                            if let p=task.progress, let r=task.routine {
                                Text("\(r.label) · \(p.done)/\(p.target) this period · \(task.points) pts").font(.caption)
                            }
                        }
                        Spacer()
                        Button(task.progress == nil ? "Complete" : "Check in") {
                            checking=task; note=""
                        }.disabled(task.progress?.can_check_in == false)
                        Menu {
                            Button("Edit task") { edited=task; editing=true }
                            Button("Archive") { store.request("archive",["id":task.id]) }
                        } label: { Image(systemName:"ellipsis") }.menuStyle(.borderlessButton).frame(width:32)
                    }
                }
            }
        }.sheet(isPresented:$editing) { TaskEditor(store:store,task:edited) }
        .sheet(item:$checking) { task in
            VStack(alignment:.leading,spacing:16) {
                Text(task.title).font(.headline)
                TextField("What did you do? (optional)",text:$note,axis:.vertical)
                if !store.error.isEmpty { Text(store.error).foregroundStyle(.red) }
                HStack {
                    Button("Cancel") { checking=nil }
                    Button("Log completion") { store.request("complete",["id":task.id,"notes":note]) { checking=nil } }
                        .keyboardShortcut(.defaultAction).disabled(store.busy)
                }
            }.padding(24).frame(width:400)
        }
    }
}

struct ClassifierForm: View {
    @ObservedObject var store: Store
    let settings: ClassifierSettings
    @State private var mode: String
    @State private var endpoint: String
    @State private var model: String
    @State private var key = ""
    @State private var forget = false
    @State private var limit: Int
    @State private var daily: Bool
    @State private var currentState: String
    @State private var idealState: String
    @State private var shareContext: Bool

    init(store: Store, settings: ClassifierSettings) {
        self.store = store
        self.settings = settings
        _mode = State(initialValue:settings.resolvedMode)
        _endpoint = State(initialValue:settings.endpoint)
        _model = State(initialValue:settings.model)
        _limit = State(initialValue:settings.resolvedLimit)
        _daily = State(initialValue:settings.daily)
        _currentState = State(initialValue:settings.currentState)
        _idealState = State(initialValue:settings.idealState)
        _shareContext = State(initialValue:settings.resolvedShareContext)
    }

    var body: some View {
        Section("Odin") {
            Picker("Classification mode", selection:$mode) {
                Text("Static activities · offline").tag("static")
                Text("Local NLP · free").tag("local")
                Text("Local NLP + API for uncertain tasks").tag("hybrid")
                Text("API for all free-form tasks").tag("api")
            }
            if (mode == "local" || mode == "hybrid") && !settings.nlpReady {
                Button("Download offline NLP models (about 120 MB)") { store.request("installNLP") }
            }
            if mode != "static" {
                TextField("Current situation (optional)",text:$currentState,axis:.vertical)
                TextField("What do you want to work toward? (optional)",text:$idealState,axis:.vertical)
            }
            if mode == "hybrid" || mode == "api" {
                TextField("API base URL",text:$endpoint)
                TextField("Model ID",text:$model)
                SecureField(settings.hasKey ? "Replace saved API key" : "API key (optional for local models)",text:$key)
                if settings.hasKey { Toggle("Forget saved key",isOn:$forget) }
                Toggle("Include my growth context in API requests",isOn:$shareContext)
                Stepper("Up to \(limit) model calls per pass",value:$limit,in:1...100)
                Text("Unresolved task titles, descriptions and candidate tags go to this endpoint. Use the model ID to choose your provider’s pricing tier.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Toggle("Classify daily at 3 AM",isOn:$daily)
            HStack {
                Button("Save settings") {
                    store.request("classifierSave",["mode":mode,"endpoint":endpoint,"model":model,"key":key,"forgetKey":forget,"daily":daily,
                        "max_calls_per_pass":limit,"limit":limit,
                        "currentState":currentState,"idealState":idealState,
                        "share_growth_context":shareContext,"shareContext":shareContext]) {
                        key=""; forget=false
                        shareContext=store.data.classifier?.resolvedShareContext ?? false
                    }
                }
                Button("Classify now") { store.request("classify") }.disabled(!store.data.running)
            }
            if let state = settings.report.state {
                Text("Last pass: \(settings.report.day ?? "") · \(state) · \(settings.report.classified ?? 0) classified · \(settings.report.pending ?? 0) pending · \(settings.report.calls ?? 0) calls · \(settings.report.errors ?? 0) provider errors")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }
}

struct OmniView: View {
    @ObservedObject var store: Store
    private func launchRaga() {
        let identifier = "org.omnios.raga"
        let workspace = NSWorkspace.shared
        let installed = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Applications/Raga.app")
        let target = Bundle(url: installed)?.bundleIdentifier == identifier
            ? installed : workspace.urlForApplication(withBundleIdentifier: identifier)
        guard let target, Bundle(url: target)?.bundleIdentifier == identifier else {
            store.error = "Install Raga.app in Applications to open the listening room."
            return
        }
        if !workspace.open(target) {
            store.error = "Raga could not open. Check the app in Applications."
        }
    }
    @State private var domain = ""
    @State private var selected = "atma"
    @State private var name = ""
    @State private var file: URL?
    var body: some View {
        Form {
            Section("Platform") {
                HStack {
                    Label(store.data.running ? "Running" : "Stopped",systemImage:"power")
                    Spacer()
                    Button(store.data.running ? "Stop Omni" : "Start Omni") { store.request(store.data.running ? "stop":"start") }
                }
                Toggle("Start Omni when I open Atma",isOn:Binding(get:{ store.data.autoStart },set:{store.request("autoStart",["enabled":$0])}))
                Button("Open Atma") {
                    NSWorkspace.shared.open(URL(fileURLWithPath: NSHomeDirectory()+"/Applications/Atma.app"))
                }
            }
            if let settings = store.data.classifier { ClassifierForm(store:store,settings:settings) }
            Section("Domains") {
                ForEach(store.data.domains,id:\.self) { entry in
                    HStack {
                        Text(entry == "atma" ? "Atma" : entry)
                        Spacer()
                        if entry == "raga" {
                            Button("Open Raga", action: launchRaga)
                        }
                        if entry != "atma" {
                            Button("Remove") { store.request("removeDomain",["name":entry]) { selected="atma" } }
                                .disabled(store.data.jobs.contains { $0.domain == entry })
                        }
                    }
                }
                HStack {
                    TextField("New domain name",text:$domain)
                    Button("Add domain") { store.request("domain",["name":domain]) {domain=""} }.disabled(domain.isEmpty)
                }
            }
            Section("Automations") {
                if store.data.jobs.isEmpty { Text("No automations configured.").foregroundStyle(.secondary) }
                ForEach(store.data.jobs) { job in
                    HStack {
                        Toggle(job.name,isOn:Binding(get:{job.enabled},set:{store.request("enable",["name":job.name,"enabled":$0])}))
                        Spacer()
                        Text(job.domain + " · " + (job.status ?? "Idle")).foregroundStyle(.secondary)
                        Button("Run") { store.request("run",["name":job.name]) }.disabled(!store.data.running || !job.enabled || job.status == "running")
                        Button { store.request("removeJob",["name":job.name]) } label: {Image(systemName:"minus.circle")}
                            .help("Remove automation").disabled(job.status == "running")
                    }
                }
                Picker("Domain",selection:$selected) {
                    ForEach(store.data.domains,id:\.self) { Text($0).tag($0) }
                }
                TextField("Automation name",text:$name)
                HStack {
                    Button(file?.lastPathComponent ?? "Choose executable…") {
                        let panel=NSOpenPanel()
                        if panel.runModal() == .OK {file=panel.url}
                    }
                    Spacer()
                    Button("Add automation") {
                        if let file { store.request("job",["name":name,"domain":selected,"path":file.path]) {name="";self.file=nil} }
                    }.disabled(file == nil || name.isEmpty)
                }
            }
        }.formStyle(.grouped)
    }
}

struct WindowContent: View {
    @StateObject var store = Store()
    let atma: Bool
    var body: some View {
        VStack(alignment:.leading,spacing:12) {
            HStack {
                Text(atma ? "Atma" : "Omni").font(.largeTitle.weight(.semibold))
                Spacer()
                if store.busy { ProgressView().controlSize(.small) }
                Button { store.request(atma ? "tasks":"platform") } label: { Image(systemName:"arrow.clockwise") }.help("Refresh")
            }
            if !store.error.isEmpty { Text(store.error).foregroundStyle(.red).textSelection(.enabled) }
            Group {
                if atma { AtmaView(store:store) } else { OmniView(store:store) }
            }.disabled(store.busy)
        }.padding(22).frame(minWidth:520,minHeight:430)
        .task { store.request(atma ? "openAtma":"platform") }
        .task(id: atma && store.data.revision != nil) {
            if atma { await store.watch() }
        }
        .onReceive(Timer.publish(every: 4, on: .main, in: .common).autoconnect()) { _ in
            if !atma && store.data.running && (!store.data.jobs.isEmpty || store.data.classifier?.report.state == "running") && store.error.isEmpty && !store.busy {
                store.request("platform")
            }
        }
    }
}

@main struct DesktopApp: App {
    var body: some Scene {
        WindowGroup { WindowContent(atma:Bundle.main.bundleIdentifier == "dev.omni.atma") }
    }
}
