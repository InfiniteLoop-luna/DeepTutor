import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The native shell already bundles dist. Cache only the browser preview's own
// versioned static assets so it can also be reopened during offline testing.
export default defineConfig({
  build: {
    target: "safari15",
    assetsInlineLimit: 0,
    rollupOptions: { output: { manualChunks: { katex: ["katex"] } } },
  },
  plugins: [
    react(),
    {
      name: "offline-preview",
      apply: "build",
      enforce: "post",
      generateBundle(_, bundle) {
        const paths = Object.keys(bundle).filter((p) => !/\.(ttf|woff)$/.test(p));
        const worker = readFileSync("src/preview-worker.js", "utf8");
        const hash = createHash("sha256").update(worker).update(readFileSync("public/logo.png"));
        for (const name of paths) {
          const entry = bundle[name];
          hash.update(name).update(entry.type === "asset" ? entry.source : entry.code);
        }
        const cache = "deeptutor-preview-" + hash.digest("hex").slice(0, 12);
        this.emitFile({
          type: "asset",
          fileName: "sw.js",
          source: "const CACHE = " + JSON.stringify(cache) + ", FILES = " +
            JSON.stringify(["logo.png", ...paths]) + ";\n" + worker,
        });
      },
    },
  ],
});
