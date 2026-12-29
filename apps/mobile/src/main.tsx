import { Capacitor } from "@capacitor/core";
import { createRoot } from "react-dom/client";
import "katex/dist/katex.min.css";
import "./styles.css";
import "./study.css";
import { App } from "./App";
import { installCatalog } from "./curriculum";
import { installBundledBank } from "./bundledBank";
import { openStore } from "./storage";

const root = createRoot(document.getElementById("root")!);

async function boot() {
  root.render(<div className="loading">正在打开本机题库…</div>);
  try {
    const store = await openStore();
    let initial = await store.load();
    const bank = document.querySelector<HTMLMetaElement>('meta[name="deeptutor-bank"]');
    if (initial.sync) {
      try { installCatalog(initial.sync.catalog); }
      catch { console.warn("Invalid saved textbook catalog, using bundled chapters"); }
    }
    // After pairing, new bundled editions must not bypass the revision preview.
    if (bank && !initial.sync && initial.bankVersion !== bank.content) {
      root.render(<div className="loading">正在将内置题库保存到本机…</div>);
      try {
        initial = await installBundledBank(store, initial, bank.content);
      } catch (error) {
        console.error("Could not install offline bank", error);
        root.render(<main className="empty">
          <h2>内置题库暂时无法导入</h2>
          <p>已保留本机题目和学习记录。请检查剩余空间后重试。</p>
          <button className="primary" onClick={() => location.reload()}>重新导入</button>
          <button className="secondary" onClick={() => root.render(<App store={store} initial={initial} />)}>使用本机题库</button>
        </main>);
        return;
      }
    }
    root.render(<App store={store} initial={initial} />);
  } catch (error) {
    console.error("Could not open study store", error);
    root.render(<main className="empty">
      <h2>暂时无法打开本机题库</h2>
      <p>请检查设备的可用空间和存储权限。重新打开前请保留现有数据。</p>
      <button className="primary" onClick={() => location.reload()}>重新打开</button>
    </main>);
  }
}
void boot();

if (import.meta.env.PROD && !Capacitor.isNativePlatform() && "serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(error => console.warn("Offline preview unavailable", error));
}
