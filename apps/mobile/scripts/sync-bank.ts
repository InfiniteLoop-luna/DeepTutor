import { spawn, spawnSync } from "node:child_process";
import { X509Certificate } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, realpathSync, renameSync, statSync, writeFileSync } from "node:fs";
import { createServer } from "node:https";
import { homedir, networkInterfaces } from "node:os";
import { dirname, join, resolve } from "node:path";
import { createInterface } from "node:readline/promises";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";
import { hashText, privateIPv4 } from "../src/sync/protocol";
import { controlPanel } from "./sync-control";
import { secret, workspaceSource } from "./sync-source";
import { SyncService, type Identity } from "./sync-service";

async function chooseAddress(requested?: string) {
  const hosts = Object.entries(networkInterfaces()).flatMap(([name, networks]) =>
    (networks ?? []).filter(n => !n.internal && n.family === "IPv4" && privateIPv4(n.address))
      .map(n => ({ name, host: n.address })));
  if (!hosts.length) throw new Error("未找到本机私有局域网地址。请连接与 iPhone 相同的网络。");
  if (requested) {
    if (!hosts.some(n => n.host === requested)) throw new Error("指定地址不属于本机私有局域网");
    return requested;
  }
  const prompt = createInterface({ input: process.stdin, output: process.stdout });
  try {
    for (const [i, n] of hosts.entries()) console.log(i + 1 + ". " + n.name + "  " + n.host);
    const index = await prompt.question("选择允许手机连接的网卡编号，回车取消 > ");
    const selected = hosts[Number(index) - 1];
    if (selected) return selected.host;
  } finally { prompt.close(); }
}

function generateIdentity(host: string) {
  const script = fileURLToPath(new URL("./sync-cert.py", import.meta.url));
  const result = spawnSync(process.env.DEEPTUTOR_BANK_PYTHON || "python", ["-E", "-P", script, host, "--pipe"],
    { windowsHide: true, timeout: 15000 });
  if (result.error || result.status !== 0) throw new Error("创建本地证书失败，请检查 Python cryptography。" +
    (result.error?.message || result.stderr?.toString("utf8")));
  return result.stdout;
}

function tlsIdentity(folder: string, host: string) {
  const path = join(folder, host + ".pem");
  const read = () => {
    const pem = readFileSync(path, "utf8");
    const cert = pem.slice(pem.indexOf("-----BEGIN CERTIFICATE-----"));
    const x509 = new X509Certificate(cert);
    return { key: pem, cert, x509 };
  };
  if (!existsSync(path) || Date.parse(read().x509.validTo) < Date.now() + 86400000) {
    const tmp = path + "." + secret();
    writeFileSync(tmp, generateIdentity(host), { mode: 0o600, flag: "wx" });
    renameSync(tmp, path);
  }
  const { key, cert, x509 } = read();
  return { key, cert, pin: x509.fingerprint256.replaceAll(":", "").toLowerCase() };
}

function fileKey(path: string) {
  const info = statSync(path, { bigint: true });
  return hashText([path, info.dev, info.ino, info.birthtimeNs].join("|"));
}

async function run() {
  const { values } = parseArgs({ options: { db: { type: "string" }, address: { type: "string" },
    check: { type: "boolean" }, "no-open": { type: "boolean" } } });
  const fallback = fileURLToPath(new URL("../../../../deeptutor-native/", import.meta.url));
  const configured = process.env.DEEPTUTOR_HOME || fallback;
  const path = resolve(values.db || process.env.DEEPTUTOR_BANK_DB || join(configured, "data/user/chat_history.db"));
  if (!existsSync(path)) throw new Error("找不到题库。请通过 --db 指定工作区的 chat_history.db 文件。");
  const database = realpathSync(path);
  const home = process.env.DEEPTUTOR_HOME || (existsSync(resolve(database, "../../../.venv")) ?
    resolve(database, "../../..") : existsSync(fallback) ? fallback : dirname(database));
  const python = process.platform === "win32" ? ".venv/Scripts/python.exe" : ".venv/bin/python";
  for (const dir of [home, fallback, fileURLToPath(new URL("../../../", import.meta.url))]) {
    if (!process.env.DEEPTUTOR_BANK_PYTHON && existsSync(join(dir, python))) {
      process.env.DEEPTUTOR_BANK_PYTHON = join(dir, python);
    }
  }
  const key = fileKey(database);
  const folder = join(process.env.LOCALAPPDATA || join(homedir(), ".local", "share"), "DeepTutor", "mobile-sync", key);
  const file = join(folder, "devices.json");
  const identity: Identity = !values.check && existsSync(file) ? JSON.parse(readFileSync(file, "utf8")) : { bank: secret(), devices: [] };
  const persist = (next: Identity) => {
    const tmp = file + "." + secret();
    writeFileSync(tmp, JSON.stringify(next), { mode: 0o600, flag: "wx" });
    renameSync(tmp, file);
  };
  const source = workspaceSource(database, home, identity.bank);
  console.log("只读题库 " + database);
  const initial = source({ subject: "", personal: false });
  const subjects = initial.catalog.filter(row => !row.parent);
  const count = initial.entries.size;
  console.log("当前 " + count + " 题、" + initial.images.size + " 张图片、" + initial.catalog.length + " 个教材节点。");
  if (values.check) {
    generateIdentity("127.0.0.1");
    return console.log("题库及证书生成检查完成，未开启网络服务。");
  }
  const host = await chooseAddress(values.address);
  if (!host) return;
  mkdirSync(folder, { mode: 0o700, recursive: true });
  const sync = new SyncService(identity, persist, scope => {
    if (fileKey(database) !== key) throw new Error("题库文件已更换，请重启服务并重新配对");
    return source(scope);
  });
  const { key: tlsKey, cert, pin } = tlsIdentity(folder, host);
  const api = createServer({ key: tlsKey, cert, minVersion: "TLSv1.2" }, (req, res) => void sync.handle(req, res));
  const control = controlPanel(sync, "https://" + host + ":45877", pin, database, subjects, count);
  const url = "http://127.0.0.1:45876/";
  const fail = (error: Error) => {
    console.error("启动失败，请检查是否已开启其他同步窗口。", error.message);
    process.exitCode = 1;
    api.close();
    control.close();
  };
  control.on("error", fail);
  api.on("error", fail);
  control.listen(45876, "127.0.0.1", () => {
    try { persist(identity); } catch (error) { return fail(error as Error); }
    api.listen(45877, host, () => {
      console.log("请在这台电脑上打开 " + url + " 生成二维码。按 Ctrl+C 停止共享。");
      if (!values["no-open"] && process.platform === "win32") {
        spawn("rundll32.exe", ["url.dll,FileProtocolHandler", url], { windowsHide: true, stdio: "ignore" })
          .on("error", () => console.log("请手动打开 " + url));
      }
    });
  });
}

run().catch((e: Error) => { console.error(e.message); process.exitCode = 1; });
