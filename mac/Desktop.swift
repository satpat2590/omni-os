import SwiftUI
import AppKit

struct Item: Codable, Identifiable {
    let id: Int, title: String, category: String, is_active: Bool, points: Int
    let description: String?, classification_method: String?
    let routine: Routine?, progress: PeriodProgress?, labels: [String]
    let is_recurring: Bool?, recurrence_pattern: String?
}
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

struct TaskEditor: View {
    @ObservedObject var store: Store
    var task: Item?
    @Environment(\.dismiss) var dismiss
    @State private var title: String
    @State private var context: String
    @State private var kind: String
    @State private var count: Int
    @State private var tag: Int
    let zone: String

    init(store: Store, task: Item?) {
        self.store = store
        self.task = task
        _title = State(initialValue:task?.title ?? "")
        _context = State(initialValue:task?.description ?? "")
        let kind = task?.routine?.kind ?? (task?.is_recurring == true ? "legacy" : "once")
        _kind = State(initialValue:kind == "interval" && task?.routine?.count == 1 ? "daily" : kind)
        _count = State(initialValue:task?.routine?.count ?? 1)
        _tag = State(initialValue:task == nil ? 0 : -1)
        zone = task?.routine?.timezone ?? TimeZone.current.identifier
    }

    var body: some View {
        Form {
            Text(task == nil ? "New task" : "Edit task").font(.headline)
            TextField("Activity", text:$title)
            TextField("Intended outcome (optional)",text:$context,axis:.vertical)
            Picker("Tag",selection:$tag) {
                if task != nil { Text("Keep current tags").tag(-1) }
                Text("Classify automatically").tag(0)
                ForEach(store.data.tag_options ?? []) { Text($0.label).tag($0.id) }
            }
            Picker("Schedule",selection:$kind) {
                Text("One time").tag("once")
                Text("Daily").tag("daily")
                Text("Every N days").tag("interval")
                Text("Days per week").tag("weekly")
                if task?.is_recurring == true && task?.routine == nil {
                    Text(task?.recurrence_pattern ?? "Existing schedule").tag("legacy")
                }
            }.onChange(of:kind) { if $0 == "weekly" { count = min(7,count) } }
            if kind == "weekly" {
                Stepper("\(count) distinct days per week",value:$count,in:1...7)
            } else if kind == "interval" {
                Stepper(count == 1 ? "Every day" : "Once every \(count) days",value:$count,in:1...365)
            }
            if ["daily","weekly","interval"].contains(kind) {
                Text("10 points per check-in · \(zone)").font(.caption)
            }
            if !store.error.isEmpty { Text(store.error).foregroundStyle(.red) }
            HStack {
                Button("Cancel") { dismiss() }
                Button("Save") {
                    var values: [String:Any] = ["title":title.trimmingCharacters(in:.whitespacesAndNewlines),"description":context]
                    if let task { values["id"] = task.id }
                    if tag >= 0 { values["tag_id"] = tag == 0 ? NSNull() as Any : tag as Any }
                    if ["daily","weekly","interval"].contains(kind) {
                        values["routine"] = ["kind":kind == "daily" ? "interval" : kind,"count":kind == "daily" ? 1 : count,"timezone":zone] as [String:Any]
                    } else if kind == "once" && task?.is_recurring == true { values["routine"] = NSNull() }
                    store.request(task == nil ? "add" : "edit",values) { dismiss() }
                }.keyboardShortcut(.defaultAction).disabled(store.busy || title.trimmingCharacters(in:.whitespacesAndNewlines).isEmpty)
            }
        }.padding(22).frame(width:470)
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
                ForEach(["Tasks","History","World Tree"],id: \.self) { Text($0) }
            }.pickerStyle(.segmented).labelsHidden()
            if !store.data.running {
                Text("Omni is stopped.").font(.title2)
                Button("Start Omni") { store.request("startAtma") }
                Spacer()
            } else if section == "World Tree" {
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
                    if !archived.isEmpty { Section("Closed tasks") { ForEach(archived) { Text($0.title) } } }
                }
            } else {
                Button("New task") { edited=nil; editing=true }
                List((store.data.tasks ?? []).filter { $0.is_active }) { task in
                    HStack {
                        VStack(alignment:.leading) {
                            Text(task.title)
                            Text(task.labels.isEmpty ? (task.classification_method == "needs_context" ? "Needs context" : task.category.capitalized) : task.labels.joined(separator:", "))
                                .font(.caption).foregroundStyle(.secondary)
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
        _mode = State(initialValue:settings.mode)
        _endpoint = State(initialValue:settings.endpoint)
        _model = State(initialValue:settings.model)
        _limit = State(initialValue:settings.limit)
        _daily = State(initialValue:settings.daily)
        _currentState = State(initialValue:settings.currentState)
        _idealState = State(initialValue:settings.idealState)
        _shareContext = State(initialValue:settings.shareContext)
    }

    var body: some View {
        Section("Atma classification") {
            Picker("Classifier", selection:$mode) {
                Text("Static activities · offline").tag("static")
                Text("Local NLP · free").tag("offline")
                Text("Local NLP + API for uncertain tasks").tag("compatible")
                Text("API for all free-form tasks").tag("api")
            }
            if (mode == "offline" || mode == "compatible") && !settings.nlpReady {
                Button("Download offline NLP models (about 120 MB)") { store.request("installNLP") }
            }
            if mode != "static" {
                TextField("Current situation (optional)",text:$currentState,axis:.vertical)
                TextField("What do you want to work toward? (optional)",text:$idealState,axis:.vertical)
            }
            if mode == "compatible" || mode == "api" {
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
                    store.request("classifierSave",["mode":mode,"endpoint":endpoint,"model":model,"key":key,"forgetKey":forget,"daily":daily,"limit":limit,
                        "currentState":currentState,"idealState":idealState,"shareContext":shareContext]) {
                        key=""; forget=false
                        shareContext=store.data.classifier?.shareContext ?? false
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
