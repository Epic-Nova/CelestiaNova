import AppKit
import SwiftUI

private let iris = Color(red: 0.74, green: 0.63, blue: 1)
private let mint = Color(red: 0.35, green: 0.94, blue: 0.77)

final class WorkspaceModel: ObservableObject {
    @Published var snapshot: [String: Any] = ["state": "starting"]
    private let process = Process()
    private let requests = Pipe()
    private let replies = Pipe()
    private var bytes = Data()

    init() {
        let args = CommandLine.arguments
        guard args.count == 4 else {
            snapshot = ["error": "Open this window through Celestia.command --desktop."]
            return
        }
        process.executableURL = URL(fileURLWithPath: args[1])
        process.arguments = ["-IB", args[2], args[3]]
        process.standardInput = requests
        process.standardOutput = replies
        process.standardError = FileHandle.nullDevice
        replies.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty { handle.readabilityHandler = nil }
            DispatchQueue.main.async { self?.receive(data) }
        }
        do { try process.run() }
        catch { snapshot = ["error": "Unable to start the desktop helper. Check Python 3.10 or later."] }
    }

    private func receive(_ data: Data) {
        if data.isEmpty {
            if snapshot["error"] == nil {
                snapshot = ["state": "offline", "error": "The background helper stopped. Reopen Celestia Desktop."]
            }
            return
        }
        bytes.append(data)
        while let boundary = bytes.firstIndex(of: 10) {
            let frame = Data(bytes[..<boundary])
            bytes.removeSubrange(...boundary)
            if let parsed = try? JSONSerialization.jsonObject(with: frame) as? [String: Any] {
                snapshot = parsed
            }
        }
    }

    func send(_ action: String, _ fields: [String: Any] = [:]) {
        guard process.isRunning else { return }
        var body = fields
        body["action"] = action
        do {
            var data = try JSONSerialization.data(withJSONObject: body)
            data.append(10)
            try requests.fileHandleForWriting.write(contentsOf: data)
            snapshot["message"] = "Waiting for workspace…"
        } catch { snapshot["message"] = "Unable to contact the local agent." }
    }

    func quit() {
        try? requests.fileHandleForWriting.close()
        if process.isRunning { process.terminate() }
        NSApp.terminate(nil)
    }
}

struct WorkspacePanel: View {
    @ObservedObject var model: WorkspaceModel
    @State private var section = "Projects"
    @State private var service = ""
    @State private var localPort = ""
    @State private var guest = ""
    @State private var shared = ""
    @State private var readDB = false
    @State private var bundle = ""
    @State private var proof = ""
    @State private var review: String?
    var state: String { model.snapshot["state"] as? String ?? "offline" }
    var running: Bool { state == "running" }
    var routes: [String: Int] { model.snapshot["routes"] as? [String: Int] ?? [:] }
    var projects: [String: Int] { model.snapshot["projects"] as? [String: Int] ?? [:] }
    var active: [String] { model.snapshot["detected"] as? [String] ?? [] }
    var members: [String] { (model.snapshot["guests"] as? [String: Any] ?? [:]).keys.sorted() }
    var services: [String] { model.snapshot["services"] as? [String] ?? [] }

    @ViewBuilder func heading(_ value: String) -> some View {
        Text(value.uppercased()).font(.system(size: 10, weight: .semibold)).tracking(1.7).foregroundColor(iris)
    }

    var header: some View {
        ZStack(alignment: .leading) {
            Canvas { ctx, size in
                let center = CGPoint(x: size.width - 54, y: 58)
                ctx.translateBy(x: center.x, y: center.y)
                ctx.rotate(by: .degrees(-23))
                for i in 1...4 {
                    let r = CGFloat(19 * i)
                    let orbit = CGRect(x: -r, y: -r * 0.53, width: r*2, height: r*1.06)
                    ctx.stroke(Path(ellipseIn: orbit), with: .color(iris.opacity(0.35)), lineWidth: 0.9)
                    let theta = Double(i) * 2.4
                    let point = CGRect(x: r * CGFloat(cos(theta)) - 2.5, y: r*0.53 * CGFloat(sin(theta)) - 2.5, width: 5, height: 5)
                    ctx.fill(Path(ellipseIn: point), with: .color(i == 2 ? mint : iris))
                }
            }.allowsHitTesting(false)
            VStack(alignment: .leading, spacing: 5) {
                heading("✦  Celestia Nova   /   Dev")
                Text(model.snapshot["workspace"] as? String ?? "Developer workspace")
                    .font(.system(size: 24, weight: .bold, design: .rounded)).lineLimit(1)
                HStack(spacing: 6) {
                    Circle().fill(running ? mint : iris).frame(width: 7, height: 7)
                    Text(state.capitalized).fontWeight(.semibold)
                    Text("·  Dev Testing").foregroundStyle(.secondary)
                }.font(.callout)
            }.padding(.trailing,110)
        }.frame(height: 95)
    }

    var projectsView: some View {
        VStack(alignment: .leading, spacing: 12) {
            heading("Local services")
            if projects.isEmpty {
                Text("Add a service and its localhost port. Starting it wakes your private test network.").foregroundStyle(.secondary)
            }
            ForEach(projects.keys.sorted(), id: \.self) { key in
                HStack {
                    Image(systemName: "desktopcomputer").foregroundColor(active.contains(key) ? mint : iris)
                    Text(key).bold()
                    Text(String(projects[key] ?? 0)).font(.system(.caption,design:.monospaced))
                    Spacer()
                    Text(active.contains(key) ? "Local" : "Waiting").foregroundStyle(.secondary)
                    Button { model.send("remove",["name":key]) } label: { Image(systemName:"minus.circle") }
                        .buttonStyle(.plain).accessibilityLabel("Remove " + key)
                }.padding(10).background(.white.opacity(0.055),in: RoundedRectangle(cornerRadius:9))
            }
            HStack {
                TextField("Service ID",text:$service)
                TextField("Port", text:$localPort).frame(width:72)
                Button("Add") {
                    model.send("add",["name":service,"port":Int(localPort) ?? 0])
                    service=""; localPort=""
                }.disabled(service.isEmpty || !(1024...65535).contains(Int(localPort) ?? 0))
            }
            Divider()
            HStack {
                heading("VPN")
                Text(model.snapshot["vpn"] as? String ?? "Checking")
                Spacer()
                Link("Profiles",destination:URL(string:"https://dashboard.network.epicnova.net/network/control/vpn/")!)
                Button("Connect") { model.send("connect") }
            }
            ForEach(routes.keys.sorted(),id: \.self) { name in
                HStack {
                    Text(name)
                    Spacer()
                    Text("VPN · " + String(routes[name] ?? 0)).font(.system(.caption,design:.monospaced))
                }
            }
            if routes["db"] != nil {
                Button("Save private database settings") { model.send("database") }.disabled(!running)
            }
            if let reset = model.snapshot["reset_at"] as? Double {
                Label("Reset " + Date(timeIntervalSince1970:reset).formatted(), systemImage:"clock.arrow.circlepath")
                Text("Unsaved test data expires after seven days. Only reviewed fixtures return.").font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    var guestView: some View {
        VStack(alignment:.leading,spacing:12) {
            heading("Invite an enrolled teammate")
            Text("Each guest uses their own VPN identity. Access expires after one hour.").foregroundStyle(.secondary)
            TextField("Teammate ID",text:$guest)
            Picker("Service",selection:$shared) {
                Text("Choose one").tag("")
                ForEach(services,id:\.self) { Text($0).tag($0) }
            }
            Toggle("Allow read-only database access",isOn:$readDB)
            Button("Invite for one hour") {
                model.send("invite",["guest":guest,"services":readDB ? [shared,"db"] : [shared],"minutes":60])
                guest=""; readDB=false
            }.disabled(guest.isEmpty || !services.contains(shared) || !running)
            Divider()
            heading("Active guests")
            if members.isEmpty { Text("Only you have access.").foregroundStyle(.secondary) }
            ForEach(members,id:\.self) { user in
                HStack {
                    Text(user)
                    Spacer()
                    Button("Revoke") { model.send("revoke",["guest":user]) }
                }
            }
        }
    }

    var promotionView: some View {
        VStack(alignment:.leading,spacing:12) {
            heading("One service at a time")
            Text("Use the signed bundle in your package outbox. Review the current stage and the test report before advancing.").foregroundStyle(.secondary)
            TextField("Bundle folder",text:$bundle)
            HStack {
                Button("Upload to Dev Testing") { review="upload" }
                Button("Check stage") { model.send("inspect",["bundle":bundle]) }
            }.disabled(bundle.isEmpty)
            Divider()
            TextField("Reviewed report SHA-256",text:$proof)
            Button("Promote one stage") { review="promote" }
                .disabled(proof.count != 64 || bundle.isEmpty)
            Text("Shared Testing and Production require a Release Manager. The uploader cannot approve Production Release.").font(.caption).foregroundStyle(.secondary)
        }.confirmationDialog("Confirm one service", isPresented: Binding(get:{review != nil}, set:{if !$0 {review=nil}}),titleVisibility:.visible) {
            Button(review == "upload" ? "Upload signed bundle" : "Advance reviewed bundle") {
                if let op=review { model.send(op,["bundle":bundle,"proof":proof]) }
                review=nil
            }
            Button("Cancel",role:.cancel) {review=nil}
        } message: {Text(bundle)}
    }

    var body: some View {
        VStack(alignment:.leading,spacing:14) {
            header
            Picker("Tools", selection:$section) {
                ForEach(["Projects","Guests","Promote"],id:\.self) {Text($0).tag($0)}
            }.labelsHidden().pickerStyle(.segmented)
            ScrollView {
                VStack(alignment:.leading,spacing:12) {
                    if section == "Projects" { projectsView }
                    else if section == "Guests" { guestView.disabled(model.snapshot["owner"] as? Bool != true) }
                    else { promotionView }
                    if let message=model.snapshot["message"] as? String, !message.isEmpty {
                        Text(message).font(.callout).textSelection(.enabled).foregroundColor(iris)
                    }
                    if let error=model.snapshot["error"] as? String {
                        Text(error).foregroundColor(.orange)
                    }
                }.frame(maxWidth:.infinity,alignment:.leading).padding(2)
            }.frame(height:315)
            Divider()
            HStack {
                Button(running ? "Pause compute" : "Wake workspace") { model.send(running ? "pause" : "wake") }
                    .buttonStyle(.borderedProminent).disabled(model.snapshot["owner"] as? Bool == false)
                Spacer()
                Button("Quit") {model.quit()}.keyboardShortcut("q")
            }
        }.padding(18).frame(width:402)
            .background(LinearGradient(colors:[Color(red:0.14,green:0.10,blue:0.22), Color(red:0.06,green:0.055,blue:0.11)],startPoint:.topTrailing,endPoint:.bottomLeading))
            .tint(iris).preferredColorScheme(.dark)
    }
}

@main
struct CelestiaDeveloper: App {
    @StateObject private var model = WorkspaceModel()
    var body: some Scene {
        MenuBarExtra {
            WorkspacePanel(model:model)
        } label: {
            Label("Celestia Nova",systemImage:model.snapshot["state"] as? String == "running" ? "sparkle.magnifyingglass" : "sparkles")
        }.menuBarExtraStyle(.window)
    }
}
