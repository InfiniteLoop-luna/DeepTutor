import { Capacitor, registerPlugin } from "@capacitor/core";
import { privateIPv4, type Scope } from "./protocol";
import type { Remote } from "./client";

export type Profile = { origin: string; id: string; bank: string; scope: Scope; wifi: boolean };
type Invitation = { origin: string; pin: string; ticket: string };
type Request = { path: string; body?: string; etag?: string; origin?: string; pin?: string; bank?: string };
const native = registerPlugin<{
  profile(): Promise<Profile | undefined>;
  request(options: Request): Promise<{ status: number; body?: string }>;
  clear(): Promise<void>;
}>("BankSync");

export const available = Capacitor.getPlatform() === "ios";
const hex = /^[0-9a-f]{64}$/;

export function readInvitation(text: string): Invitation {
  try {
    const { origin, pin, ticket, v } = JSON.parse(text);
    const host = typeof origin === "string" && /^https:\/\/([\d.]+):45877$/.exec(origin)?.[1];
    if (v === 1 && host && privateIPv4(host) && typeof pin === "string" && hex.test(pin) &&
      typeof ticket === "string" && hex.test(ticket)) return { origin, pin, ticket };
  } catch { /* Unknown QR codes are never opened as links. */ }
  throw new Error("请拍摄电脑同步页面上完整的 DeepTutor 配对码。");
}

async function scan() {
  const { Camera } = await import("@capacitor/camera");
  const photo = await Camera.takePhoto({ targetWidth: 1800, targetHeight: 1800, quality: 95,
    correctOrientation: true, saveToGallery: false }).catch(() => undefined);
  if (!photo?.webPath) throw new Error("未拍摄配对码。请允许相机权限后再试。");
  const image = new Image();
  image.src = photo.webPath;
  await image.decode();
  const canvas = document.createElement("canvas");
  try {
    const w = canvas.width = image.naturalWidth;
    const h = canvas.height = image.naturalHeight;
    const context = canvas.getContext("2d")!;
    context.drawImage(image, 0, 0);
    const qr = (await import("jsqr")).default(context.getImageData(0, 0, w, h).data, w, h);
    return readInvitation(qr?.data ?? "");
  } finally { canvas.width = canvas.height = 0; }
}

export async function getProfile() {
  const profile = available ? await native.profile() : undefined;
  return profile?.id ? profile : undefined;
}

let retryAfter = 0;
async function call(options: Request) {
  if (Date.now() < retryAfter) throw new Error("检查过于频繁，请稍后再试。");
  const response = await native.request(options);
  if (options.path === "/progress") {
    if (response.status === 404) throw new Error("请在电脑上用新版同步脚本重启服务。");
    if (response.status === 503) throw new Error("电脑保存汇总失败，请检查电脑可用空间。");
  }
  const pairing = options.path.startsWith("/pair");
  switch (response.status) {
    case 200: case 202: return response;
    case 304: if (options.path === "/manifest" && options.etag) return response; break;
    case 401: throw new Error("这台手机的授权已失效，请重新扫码配对。");
    case 403: case 410: throw new Error(pairing ? "配对码已失效，请在电脑上生成新码。" : "这次预览已过期，请重新检查更新。");
    case 429: retryAfter = Date.now() + 60_000; throw new Error("检查过于频繁，请 1 分钟后再试。");
    case 503: throw new Error("电脑暂时无法生成题库，请检查电脑同步窗口后重试。");
  }
  throw new Error("题库服务响应异常，请检查电脑同步窗口。");
}

export async function pair(signal: AbortSignal, showCode: (code: string, origin: string, scope: Scope) => void) {
  const { ticket, origin, pin } = await scan();
  if (signal.aborted) return;
  const first = await call({ origin, pin, path: "/pair", body: JSON.stringify({ ticket }) });
  const { code, proof, bank, scope } = JSON.parse(first.body ?? "{}");
  if (first.status !== 202 || !/^\d{6}$/.test(code) || !hex.test(proof) || !hex.test(bank) ||
      typeof scope?.subject !== "string" || typeof scope.personal !== "boolean") throw new Error("配对响应无效。");
  if (signal.aborted) return;
  showCode(code, origin, scope);
  const until = Date.now() + 120_000;
  while (!signal.aborted && Date.now() < until) {
    await new Promise(resolve => setTimeout(resolve, 1600));
    if (signal.aborted) return;
    const result = await call({ origin, pin, bank, path: "/pair/confirm", body: JSON.stringify({ proof }) });
    if (result.status === 200) {
      const device = await getProfile();
      if (!device || device.bank !== bank) throw new Error("未能读取配对信息。");
      return device;
    }
  }
  if (!signal.aborted) throw new Error("等待电脑确认超时，请重新扫码。");
}

export function connection(device: Profile): Remote {
  return { ...device, async request(path, body, etag) {
    const response = await call({ path, body: JSON.stringify(body), etag });
    if (response.status === 304) return null;
    if (response.status !== 200 || !response.body) throw new Error("题库响应为空。");
    return path.includes("/images/") ? response.body : JSON.parse(response.body);
  } };
}

export async function disconnect() {
  let revoked = true;
  try { await call({ path: "/pair/current" }); }
  catch { revoked = false; }
  await native.clear();
  return revoked;
}
