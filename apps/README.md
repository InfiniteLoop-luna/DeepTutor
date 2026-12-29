# DeepTutor Apps

Clients that host DeepTutor outside a browser tab. Each folder is
self-contained (its own README, dependencies and build scripts) and never
copies core code. The desktop clients display the `web/` interface. The iPhone
client packages a separate offline study interface and stores progress on-device.

| Folder     | Client                  | Platforms          | Status                     |
| ---------- | ----------------------- | ------------------ | -------------------------- |
| `desktop/` | Open DeepTutor (Electron) | MacOS (Apple Silicon, Intel), Windows (x64) | Preview, built on every release |
| `desktop-client/` | DeepTutor Remote Desktop Client (Electron) | Windows (x64) | Portable client for an existing server |
| [`mobile/`](mobile/README.md) | DeepTutor (Capacitor) | iPhone | In development, [local-first design](../docs-for-dev/MOBILE.md) |

Bundled desktop platforms share `desktop/`; each build target has its own folder in
`desktop/platforms/`, so a Linux build belongs there rather than in a new app.
Mobile study works independently of the Python core.

Every app is versioned with the core it ships and names itself in full, e.g.
`Open DeepTutor for MacOS with Apple Silicon v<version>` or
`Open DeepTutor for Windows v<version>`, next to the web UI's
`Open DeepTutor Web v<version>`.
