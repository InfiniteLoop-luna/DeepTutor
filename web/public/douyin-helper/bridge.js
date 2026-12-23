// Only accept a scan initiated by a visible, trusted click on the local question bank.
if (location.port === "3782" && window === window.top) {
  function ready() { document.documentElement.dataset.dtDouyin = "1"; }
  if (document.documentElement) ready();
  else document.addEventListener("DOMContentLoaded", ready, { once: true });

  let clickAt = -Infinity;
  let pending = "";
  document.addEventListener("click", event => {
    if (event.isTrusted && event.target.closest?.('[data-douyin-scan="true"]')) {
      clickAt = performance.now();
    }
  }, true);
  function result(message) {
    if (!pending || message.id !== pending) return;
    pending = "";
    window.postMessage({ ...message, type: "dt.douyin.result" }, location.origin);
  }
  window.addEventListener("message", event => {
    const data = event.data;
    if (event.origin !== location.origin || event.source !== window ||
        location.pathname !== "/space/questions" || data?.type !== "dt.douyin.scan" ||
        performance.now() - clickAt > 1500 || typeof data.id !== "string") return;
    clickAt = -Infinity;
    pending = data.id;
    chrome.runtime.sendMessage({ type: "open", id: data.id }).then(ok=>{
      if(!ok)result({id:data.id, error:"无法打开抖音，请重试。"});
    }).catch(()=>result({id:data.id,error:"助手连接中断，请刷新页面。"}));
  });
  chrome.runtime.onMessage.addListener(message => {
    if (message.type === "return") result(message);
  });
}
