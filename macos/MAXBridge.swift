// MAX Bridge — значок в строке меню macOS, который показывает уведомления MAX
// из виртуальной машины Windows. Работает в паре с max_forwarder.py в Windows.
// Сборка из корня проекта: bash build/build.sh

import Cocoa
import Network
import ServiceManagement
import UniformTypeIdentifiers
import UserNotifications

// Значения по умолчанию для Parallels. Адрес можно изменить в меню.
let defaultBindHost = "10.211.55.2"
let bindPort: UInt16 = 8765
let token = "kmlB3AgeTZwGzI07xA8-G4IKKxtMcdWN"
let parallelsBundleID = "com.parallels.desktop.console"
let focusValidSeconds: TimeInterval = 30   // сколько Windows может «забрать» клик

// MARK: - Разбор HTTP-запроса

struct HTTPRequest {
    let method: String
    let path: String
    let headers: [String: String]
    let body: Data

    /// nil — запрос ещё не пришёл целиком.
    init?(_ data: Data) {
        guard let sep = data.range(of: Data("\r\n\r\n".utf8)),
              let head = String(data: data[data.startIndex..<sep.lowerBound], encoding: .utf8)
        else { return nil }
        var lines = head.components(separatedBy: "\r\n")
        guard !lines.isEmpty else { return nil }
        let first = lines.removeFirst().split(separator: " ")
        guard first.count >= 2 else { return nil }
        var h: [String: String] = [:]
        for line in lines {
            if let i = line.firstIndex(of: ":") {
                let name = line[line.startIndex..<i].lowercased()
                h[name] = line[line.index(after: i)...].trimmingCharacters(in: .whitespaces)
            }
        }
        let length = max(0, Int(h["content-length"] ?? "0") ?? 0)
        let bodyStart = sep.upperBound
        guard data.endIndex - bodyStart >= length else { return nil }
        method = String(first[0])
        path = String(first[1])
        headers = h
        body = Data(data[bodyStart..<(bodyStart + length)])
    }
}

// MARK: - Приложение

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate, UNUserNotificationCenterDelegate {
    private var statusItem: NSStatusItem!
    private let statusLine = NSMenuItem(title: "Запуск…", action: nil, keyEquivalent: "")
    private let lastLine = NSMenuItem(title: "Уведомлений пока не было", action: nil, keyEquivalent: "")
    private let pauseItem = NSMenuItem(title: "Не беспокоить", action: nil, keyEquivalent: "")
    private let loginItem = NSMenuItem(title: "Запускать при входе", action: nil, keyEquivalent: "")
    private var listener: NWListener?
    private var listenerRetry: Task<Void, Never>?
    private var paused = false
    private var focusRequestedAt: Date?
    private var bindHost: String {
        UserDefaults.standard.string(forKey: "bindHost") ?? defaultBindHost
    }
    private var virtualizationBundleID: String {
        UserDefaults.standard.string(forKey: "virtualizationBundleID") ?? parallelsBundleID
    }
    private let timeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.timeStyle = .short
        return f
    }()

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        setIcon(unread: false)

        let menu = NSMenu()
        menu.delegate = self
        statusLine.isEnabled = false
        lastLine.isEnabled = false
        menu.addItem(statusLine)
        menu.addItem(lastLine)
        menu.addItem(.separator())

        let openItem = NSMenuItem(title: "Открыть MAX", action: #selector(openMax), keyEquivalent: "")
        openItem.target = self
        menu.addItem(openItem)

        pauseItem.action = #selector(togglePause)
        pauseItem.target = self
        menu.addItem(pauseItem)

        loginItem.action = #selector(toggleLogin)
        loginItem.target = self
        menu.addItem(loginItem)

        menu.addItem(.separator())
        let addressItem = NSMenuItem(title: "Адрес приёмника…", action: #selector(changeBindHost),
                                     keyEquivalent: "")
        addressItem.target = self
        menu.addItem(addressItem)
        let virtualizationItem = NSMenuItem(title: "Приложение виртуализации…",
                                            action: #selector(chooseVirtualizationApp), keyEquivalent: "")
        virtualizationItem.target = self
        menu.addItem(virtualizationItem)

        menu.addItem(.separator())
        let quitItem = NSMenuItem(title: "Выход", action: #selector(quit), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)
        statusItem.menu = menu

        let center = UNUserNotificationCenter.current()
        center.delegate = self
        center.requestAuthorization(options: [.alert, .sound]) { _, _ in }

        refreshLoginItem()
        startListener()
    }

    // MARK: Значок и меню

    private func setIcon(unread: Bool) {
        let image = NSImage(systemSymbolName: unread ? "message.fill" : "message",
                            accessibilityDescription: "MAX Bridge")
        image?.isTemplate = true
        statusItem.button?.image = image
    }

    func menuWillOpen(_ menu: NSMenu) {
        setIcon(unread: false)
        refreshLoginItem()
    }

    @objc private func togglePause() {
        paused.toggle()
        pauseItem.state = paused ? .on : .off
    }

    @objc private func quit() {
        NSApp.terminate(nil)
    }

    @objc private func toggleLogin() {
        if #available(macOS 13.0, *) {
            let service = SMAppService.mainApp
            do {
                if service.status == .enabled {
                    try service.unregister()
                } else {
                    try service.register()
                    if service.status == .requiresApproval {
                        SMAppService.openSystemSettingsLoginItems()
                    }
                }
            } catch {
                showAlert("Не получилось включить автозапуск (\(error.localizedDescription)). "
                          + "Добавьте MAX Bridge вручную: Системные настройки → Основные → Объекты входа.")
            }
        }
        refreshLoginItem()
    }

    private func refreshLoginItem() {
        if #available(macOS 13.0, *) {
            loginItem.state = SMAppService.mainApp.status == .enabled ? .on : .off
        } else {
            loginItem.isHidden = true
        }
    }

    private func showAlert(_ text: String) {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = "MAX Bridge"
        alert.informativeText = text
        alert.runModal()
    }

    // MARK: Настройки виртуальной машины

    @objc private func changeBindHost() {
        let alert = NSAlert()
        alert.messageText = "Адрес приёмника"
        alert.informativeText = "Укажите IPv4-адрес Mac в сети виртуальной машины."
        alert.addButton(withTitle: "Сохранить")
        alert.addButton(withTitle: "Отмена")
        let field = NSTextField(string: bindHost)
        field.frame.size = NSSize(width: 260, height: field.intrinsicContentSize.height)
        alert.accessoryView = field
        alert.window.initialFirstResponder = field
        NSApp.activate(ignoringOtherApps: true)
        guard alert.runModal() == .alertFirstButtonReturn else { return }

        let address = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let ip = IPv4Address(address), ip != IPv4Address.any else {
            showAlert("Укажите конкретный IPv4-адрес Mac, например \(defaultBindHost).")
            return
        }
        guard address != bindHost else { return }
        UserDefaults.standard.set(address, forKey: "bindHost")
        listener?.cancel()
        listener = nil
        startListener()
    }

    @objc private func chooseVirtualizationApp() {
        let panel = NSOpenPanel()
        panel.title = "Приложение виртуализации"
        panel.allowedContentTypes = [.applicationBundle]
        panel.directoryURL = URL(fileURLWithPath: "/Applications", isDirectory: true)
        panel.prompt = "Выбрать"
        NSApp.activate(ignoringOtherApps: true)
        guard panel.runModal() == .OK, let url = panel.url else { return }
        guard let id = Bundle(url: url)?.bundleIdentifier else {
            showAlert("Не удалось определить идентификатор выбранного приложения.")
            return
        }
        UserDefaults.standard.set(id, forKey: "virtualizationBundleID")
    }

    /// Показывает приложение виртуализации и отмечает запрос на открытие MAX.
    @objc private func openMax() {
        focusRequestedAt = Date()
        setIcon(unread: false)

        // Активируем уже запущенное приложение, чтобы не открывать окно менеджера ВМ.
        if let app = NSRunningApplication.runningApplications(withBundleIdentifier: virtualizationBundleID).first {
            if #available(macOS 14.0, *) {
                // В macOS 14+ чужое приложение можно активировать, только уступив ему фокус.
                NSApp.activate()
                NSApp.yieldActivation(to: app)
                app.activate()
            } else {
                app.activate(options: [.activateIgnoringOtherApps])
            }
            return
        }

        let ws = NSWorkspace.shared
        guard let url = ws.urlForApplication(withBundleIdentifier: virtualizationBundleID) else {
            showAlert("Укажите установленное приложение в меню «Приложение виртуализации…».")
            return
        }
        let config = NSWorkspace.OpenConfiguration()
        config.activates = true
        ws.openApplication(at: url, configuration: config, completionHandler: nil)
    }

    // MARK: Уведомления

    private func show(title: String, body: String) {
        lastLine.title = "Последнее: \(title.prefix(40)) — \(timeFormatter.string(from: Date()))"
        setIcon(unread: true)
        guard !paused else { return }
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        let request = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(request)
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .list, .sound])
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        Task { @MainActor in self.openMax() }
        completionHandler()
    }

    // MARK: Сетевой приёмник

    private func startListener() {
        listenerRetry?.cancel()
        listenerRetry = nil
        statusLine.title = "Подключаюсь к сети…"
        let params = NWParameters.tcp
        params.allowLocalEndpointReuse = true
        params.requiredLocalEndpoint = .hostPort(host: NWEndpoint.Host(bindHost),
                                                 port: NWEndpoint.Port(rawValue: bindPort)!)
        guard let l = try? NWListener(using: params) else {
            retryLater()
            return
        }
        l.stateUpdateHandler = { state in
            Task { @MainActor in self.listenerChanged(l, state) }
        }
        l.newConnectionHandler = { conn in
            Task { @MainActor in self.accept(conn) }
        }
        listener = l
        l.start(queue: .main)
    }

    private func listenerChanged(_ l: NWListener, _ state: NWListener.State) {
        guard listener === l else { return }
        switch state {
        case .ready:
            statusLine.title = "Работает: \(bindHost):\(bindPort)"
        case .failed, .waiting:
            l.cancel()
            listener = nil
            retryLater()
        default:
            break
        }
    }

    private func retryLater() {
        statusLine.title = "Жду адрес \(bindHost):\(bindPort)"
        listenerRetry?.cancel()
        listenerRetry = Task { @MainActor [weak self] in
            do {
                try await Task.sleep(nanoseconds: 15_000_000_000)
            } catch {
                return
            }
            if let self, self.listener == nil { self.startListener() }
        }
    }

    private func accept(_ conn: NWConnection) {
        conn.start(queue: .main)
        receive(conn, Data())
        // Страховка от зависших соединений.
        DispatchQueue.main.asyncAfter(deadline: .now() + 10) { conn.cancel() }
    }

    private func receive(_ conn: NWConnection, _ buffer: Data) {
        conn.receive(minimumIncompleteLength: 1, maximumLength: 8192) { chunk, _, done, error in
            let failed = error != nil
            Task { @MainActor in self.received(conn, buffer, chunk, done, failed) }
        }
    }

    private func received(_ conn: NWConnection, _ buffer: Data, _ chunk: Data?, _ done: Bool, _ failed: Bool) {
        var buf = buffer
        if let chunk { buf.append(chunk) }
        if buf.count > 16384 {
            reply(conn, "413 Payload Too Large")
        } else if let request = HTTPRequest(buf) {
            process(request, conn)
        } else if done || failed {
            conn.cancel()
        } else {
            receive(conn, buf)
        }
    }

    private func process(_ req: HTTPRequest, _ conn: NWConnection) {
        guard req.headers["x-token"] == token else {
            reply(conn, "403 Forbidden")
            return
        }
        // Windows раз в секунду спрашивает, нажимали ли на уведомление.
        if req.method == "GET" && req.path == "/focus" {
            var answer = "0"
            if let t = focusRequestedAt, Date().timeIntervalSince(t) < focusValidSeconds {
                answer = "1"
            }
            focusRequestedAt = nil
            reply(conn, "200 OK", body: answer)
            return
        }
        if req.method == "POST" && req.path == "/" && req.body.count <= 4096,
           let obj = (try? JSONSerialization.jsonObject(with: req.body)) as? [String: Any] {
            let title = String(((obj["title"] as? String) ?? "MAX").prefix(100))
            let body = String(((obj["body"] as? String) ?? "").prefix(300))
            show(title: title, body: body)
            reply(conn, "204 No Content")
            return
        }
        reply(conn, "400 Bad Request")
    }

    private func reply(_ conn: NWConnection, _ status: String, body: String = "") {
        let text = "HTTP/1.1 \(status)\r\nContent-Length: \(body.utf8.count)\r\nConnection: close\r\n\r\n\(body)"
        conn.send(content: Data(text.utf8), completion: .contentProcessed { _ in conn.cancel() })
    }
}

// MARK: - Точка входа

@main
struct MAXBridgeMain {
    @MainActor
    static func main() {
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        app.setActivationPolicy(.accessory)   // без значка в Dock
        app.run()
    }
}
