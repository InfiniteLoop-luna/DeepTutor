import Capacitor
import Foundation
import Security

final class StudyViewController: CAPBridgeViewController {
    override func capacitorDidLoad() {
        bridge?.registerPluginInstance(StudyAIPlugin())
        bridge?.registerPluginInstance(BankSyncPlugin())
    }
}

private final class NoRedirects: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

@objc(StudyAIPlugin)
public final class StudyAIPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "StudyAIPlugin"
    public let jsName = "StudyAI"
    public let pluginMethods: [CAPPluginMethod] = ["profile", "configure", "clear", "complete", "cancel"].map {
        CAPPluginMethod(name: $0, returnType: CAPPluginReturnPromise)
    }

    private struct Account: Codable {
        let endpoint: String
        let model: String
        let key: String

        var url: URL? {
            guard let address = URL(string: endpoint), address.scheme == "https", address.host != nil,
                  address.user == nil, address.password == nil, address.query == nil,
                  address.fragment == nil, address.path.hasSuffix("/chat/completions") else { return nil }
            return address
        }
    }

    private let item: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: (Bundle.main.bundleIdentifier ?? "DeepTutor") + ".StudyAI",
        kSecAttrAccount as String: "provider"
    ]

    private let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.urlCredentialStorage = nil
        config.timeoutIntervalForRequest = 120
        config.timeoutIntervalForResource = 120
        return URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
    }()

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

    @objc func profile(_ call: CAPPluginCall) {
        do {
            guard let saved = try account() else { return call.resolve() }
            call.resolve(["endpoint": saved.endpoint, "model": saved.model])
        } catch {
            call.reject("Keychain unavailable")
        }
    }

    @objc func configure(_ call: CAPPluginCall) {
        guard let endpoint = call.getString("endpoint"), let model = call.getString("model"), !model.isEmpty,
              let key = call.getString("key"), !key.isEmpty, key.utf8.allSatisfy({ (33...126).contains($0) })
        else { return call.reject("Invalid profile") }
        let saved = Account(endpoint: endpoint, model: model, key: key)
        guard saved.url != nil, let data = try? JSONEncoder().encode(saved) else {
            return call.reject("Invalid configuration")
        }
        let attributes: [String: Any] = [
            kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
            kSecValueData as String: data
        ]
        var status = SecItemUpdate(item as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound {
            status = SecItemAdd(item.merging(attributes) { _, value in value } as CFDictionary, nil)
        }
        guard status == errSecSuccess else { return call.reject("Keychain write failed") }
        call.resolve()
    }

    @objc func clear(_ call: CAPPluginCall) {
        let status = SecItemDelete(item as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else {
            return call.reject("Keychain delete failed")
        }
        call.resolve()
    }

    @objc func complete(_ call: CAPPluginCall) {
        // Use the endpoint paired with this key. A stale screen cannot change its destination.
        guard let saved = try? account(), let url = saved.url,
              call.getString("endpoint") == saved.endpoint, call.getString("model") == saved.model,
              let id = call.getString("id"), let body = call.getString("body") else {
            return call.reject("Unavailable profile")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.httpBody = Data(body.utf8)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("Bearer " + saved.key, forHTTPHeaderField: "Authorization")
        let task = session.dataTask(with: request) { data, response, error in
            guard error == nil, let http = response as? HTTPURLResponse else {
                return call.reject("Request failed")
            }
            let ok = (200..<300).contains(http.statusCode)
            let text = ok ? String(data: data ?? Data(), encoding: .utf8) : nil
            call.resolve(["status": http.statusCode, "body": text ?? ""])
        }
        task.taskDescription = id
        task.resume()
    }

    @objc func cancel(_ call: CAPPluginCall) {
        guard let id = call.getString("id") else { return call.reject("Missing task") }
        session.getAllTasks { tasks in
            for task in tasks where task.taskDescription == id { task.cancel() }
            call.resolve()
        }
    }
}
