import Capacitor
import CryptoKit
import Foundation
import Network
import Security

// Trust only the exact certificate selected on the PC, for its private IP.
// Never install a root in the OS trust store or forward a request to a redirect.
private final class BankIdentity: NSObject, URLSessionTaskDelegate {
    let host: String
    let pin: String

    init(host: String, pin: String) {
        self.host = host
        self.pin = pin
        super.init()
    }

    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }

    func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        let space = challenge.protectionSpace
        guard space.authenticationMethod == NSURLAuthenticationMethodServerTrust, space.host == host,
              let trust = space.serverTrust,
              let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate], let leaf = chain.first,
              SHA256.hash(data: SecCertificateCopyData(leaf) as Data).map({ String(format: "%02x", $0) }).joined() == pin,
              SecTrustSetPolicies(trust, SecPolicyCreateSSL(true, host as CFString)) == errSecSuccess,
              SecTrustSetAnchorCertificates(trust, [leaf] as CFArray) == errSecSuccess,
              SecTrustSetAnchorCertificatesOnly(trust, true) == errSecSuccess,
              SecTrustSetNetworkFetchAllowed(trust, false) == errSecSuccess,
              SecTrustEvaluateWithError(trust, nil) else {
            completionHandler(.cancelAuthenticationChallenge, nil)
            return
        }
        completionHandler(.useCredential, URLCredential(trust: trust))
    }
}

@objc(BankSyncPlugin)
public final class BankSyncPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "BankSyncPlugin"
    public let jsName = "BankSync"
    public let pluginMethods: [CAPPluginMethod] = ["profile", "request", "clear"].map {
        CAPPluginMethod(name: $0, returnType: CAPPluginReturnPromise)
    }

    private struct Scope: Codable {
        let subject: String
        let personal: Bool
    }

    private struct Device: Codable {
        let bank: String
        let scope: Scope
        let id: String
        let token: String
    }

    private struct Account: Codable {
        let origin: String
        let pin: String
        let device: Device
    }

    private let monitor = NWPathMonitor()
    private let queue = DispatchQueue(label: "DeepTutor.BankSync")
    private var session: URLSession?
    private var sessionKey = ""
    private let item: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: (Bundle.main.bundleIdentifier ?? "DeepTutor") + ".BankSync",
        kSecAttrAccount as String: "computer"
    ]

    public override func load() {
        super.load()
        monitor.pathUpdateHandler = { _ in }
        monitor.start(queue: queue)
    }

    deinit {
        monitor.cancel()
        session?.invalidateAndCancel()
    }

    private func account() throws -> Account? {
        var query = item
        query[kSecReturnData as String] = true
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let data = result as? Data else {
            throw NSError(domain: NSOSStatusErrorDomain, code: Int(status))
        }
        return try JSONDecoder().decode(Account.self, from: data)
    }

    private func save(_ account: Account) throws {
        let attributes: [String: Any] = [
            kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
            kSecValueData as String: try JSONEncoder().encode(account)
        ]
        var status = SecItemUpdate(item as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound {
            status = SecItemAdd(item.merging(attributes) { _, new in new } as CFDictionary, nil)
        }
        if status != errSecSuccess { throw NSError(domain: NSOSStatusErrorDomain, code: Int(status)) }
    }

    @objc func profile(_ call: CAPPluginCall) {
        do {
            guard let saved = try account() else { return call.resolve() }
            let d = saved.device
            let path = monitor.currentPath
            call.resolve(["origin": saved.origin, "bank": d.bank, "id": d.id,
                          "scope": ["subject": d.scope.subject, "personal": d.scope.personal] as [String: Any],
                          "wifi": path.status == .satisfied && path.usesInterfaceType(.wifi)])
        } catch { call.reject("无法读取配对信息，请解锁手机后重试。") }
    }

    @objc func clear(_ call: CAPPluginCall) {
        queue.async {
            self.session?.invalidateAndCancel()
            self.session = nil
            let status = SecItemDelete(self.item as CFDictionary)
            guard status == errSecSuccess || status == errSecItemNotFound else {
                return call.reject("无法清除配对信息。")
            }
            call.resolve()
        }
    }

    private func privateHost(_ origin: String) -> String? {
        guard let url = URL(string: origin), let host = url.host, origin == "https://\(host):45877" else { return nil }
        let parts = host.components(separatedBy: ".")
        let ip = parts.compactMap { UInt8($0) }
        guard ip.count == 4, ip.map({ String($0) }) == parts,
              ip[0] == 10 || (ip[0] == 172 && (16...31).contains(ip[1])) ||
                (ip[0] == 192 && ip[1] == 168) else { return nil }
        return host
    }

    private func connection(_ host: String, pin: String) -> URLSession {
        let key = host + "|" + pin
        if let saved = session, key == sessionKey { return saved }
        session?.invalidateAndCancel()
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.urlCredentialStorage = nil
        config.allowsCellularAccess = false
        config.timeoutIntervalForRequest = 25
        config.timeoutIntervalForResource = 60
        let next = URLSession(configuration: config, delegate: BankIdentity(host: host, pin: pin), delegateQueue: nil)
        session = next
        sessionKey = key
        return next
    }

    private func hex(_ text: String) -> Bool {
        text.utf8.count == 64 && text.utf8.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
    }

    @objc func request(_ call: CAPPluginCall) {
        queue.async { self.send(call) }
    }

    private func send(_ call: CAPPluginCall) {
        let path = call.getString("path") ?? ""
        let pairing = path == "/pair" || path == "/pair/confirm"
        guard pairing || path == "/manifest" || path == "/pair/current" || path == "/progress" ||
                path.range(of: #"^/snapshots/[a-f0-9]{64}/(check|entries|catalog|images/[a-f0-9]{64})\z"#,
                           options: .regularExpression) != nil else { return call.reject("题库请求无效。") }
        let saved: Account? = pairing ? nil : (try? account())
        guard let origin = pairing ? call.getString("origin") : saved?.origin,
              let pin = pairing ? call.getString("pin") : saved?.pin,
              let host = privateHost(origin), hex(pin),
              let url = URL(string: origin + "/mobile-sync/v1" + path) else { return call.reject("请重新扫码配对。") }
        var req = URLRequest(url: url)
        if let device = saved?.device {
            req.setValue("Bearer " + device.token, forHTTPHeaderField: "Authorization")
        }
        if path == "/pair/current" {
            req.httpMethod = "DELETE"
        } else if pairing || path.hasSuffix("/entries") || path == "/progress" {
            guard let body = call.getString("body"), body.utf8.count <= 8192 else { return call.reject("题库请求过大。") }
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = Data(body.utf8)
        } else if path == "/manifest", let etag = call.getString("etag"), hex(etag) {
            req.setValue("\"\(etag)\"", forHTTPHeaderField: "If-None-Match")
        }
        connection(host, pin: pin).dataTask(with: req) { data, response, error in
            guard error == nil, let http = response as? HTTPURLResponse else {
                return call.reject("无法连接已验证的电脑。请检查同一 Wi-Fi、本地网络权限和同步窗口，电脑地址变化后请重新扫码。")
            }
            let status = http.statusCode
            guard status == 200 || status == 202 else { return call.resolve(["status": status]) }
            guard let bytes = data, bytes.count <= 16 * 1024 * 1024 else { return call.reject("题库响应异常。") }
            if path == "/pair/confirm" {
                if status == 202 { return call.resolve(["status": status]) }
                do {
                    let device = try JSONDecoder().decode(Device.self, from: bytes)
                    guard self.hex(device.bank), self.hex(device.token), device.bank == call.getString("bank") else {
                        return call.reject("电脑题库身份已改变，请重新配对。")
                    }
                    try self.save(Account(origin: origin, pin: pin, device: device))
                    // The device token stays native. JS only gets the public profile.
                    call.resolve(["status": status])
                } catch { call.reject("配对凭据无法保存，请重新配对。") }
                return
            }
            let body = path.contains("/images/") ? bytes.base64EncodedString() : String(decoding: bytes, as: UTF8.self)
            call.resolve(["status": status, "body": body])
        }.resume()
    }
}
