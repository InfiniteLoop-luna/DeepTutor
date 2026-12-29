import { readFileSync } from "node:fs";
import { createServer } from "node:http";
import QRCode from "qrcode";
import type { CatalogRow } from "../src/curriculum";
import { HttpError, json, onError, readBody, type SyncService } from "./sync-service";
import { secret } from "./sync-source";

export function controlPanel(sync: SyncService, origin: string, pin: string, workspace: string,
                             subjects: CatalogRow[], count: number) {
  const nonce = secret();
  const html = readFileSync(new URL("./sync-control.html", import.meta.url), "utf8").replaceAll("__NONCE__", nonce);
  const server = createServer(async (req, res) => {
    res.setHeader("Cache-Control", "no-store");
    res.setHeader("Content-Security-Policy", "default-src 'none'; img-src data:; style-src 'unsafe-inline'; " +
      "script-src 'nonce-" + nonce + "'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'");
    res.setHeader("Referrer-Policy", "no-referrer");
    try {
      const address = server.address();
      if (!address || typeof address === "string" || req.headers.host !== "127.0.0.1:" + address.port) {
        throw new HttpError(403);
      }
      if (req.url === "/" && req.method === "GET") {
        res.setHeader("Content-Type", "text/html; charset=utf-8");
        return res.end(html);
      }
      if (req.url !== "/manage" || req.method !== "POST" || req.headers.origin !== "http://" + req.headers.host ||
          req.headers["x-control"] !== nonce) throw new HttpError(403);
      const { action, subject, personal, code, id } = await readBody(req);
      if (action === "invite") {
        if (typeof personal !== "boolean" || typeof subject !== "string" ||
            (subject && !subjects.some(row => row.id === subject))) throw new HttpError(400);
        sync.createInvite({ subject, personal });
      } else if (action === "approve") sync.approve(String(code));
      else if (action === "revoke") sync.revoke(String(id));
      else if (action === "cancel") sync.cancel();
      else if (action !== "status") throw new HttpError(400);
      const { invite, pending, devices } = sync.status();
      const qr = invite && await QRCode.toDataURL(JSON.stringify({ v: 1, origin, pin, ticket: invite.ticket }), {
        width: 336, margin: 3, errorCorrectionLevel: "M",
      });
      json(res, { origin, workspace, count, subjects, devices, pending, qr, expires: invite?.expires, scope: invite?.scope });
    } catch (error) { onError(res, error); }
  });
  return server;
}
