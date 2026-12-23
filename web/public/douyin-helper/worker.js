// Store the two tab IDs, never credentials or the contents of a collection.
const url = "https://www.douyin.com/user/self?showTab=collection";
const key = id => "scan." + id;
async function route(message, sender) {
  const tab = sender.tab?.id;
  if (tab === undefined || sender.frameId !== 0 || !sender.url) return false;
  const page = new URL(sender.url);
  if (message.type === "open") {
    if (!["http://127.0.0.1:3782","http://localhost:3782"].includes(page.origin) ||
        page.pathname !== "/space/questions" || !/^[a-f0-9-]{36}$/.test(message.id)) return false;
    const target = await chrome.tabs.create({ url: "about:blank", openerTabId: tab });
    await chrome.storage.session.set({[key(target.id)]:{ tab, id:message.id, until:Date.now()+180000 }});
    await chrome.tabs.update(target.id,{ url });
    return true;
  }
  if (page.origin !== "https://www.douyin.com" || page.pathname !== "/user/self") return false;
  const scan = (await chrome.storage.session.get(key(tab)))[key(tab)];
  if (!scan || Date.now() > scan.until) return false;
  if (message.type === "ready") return true;
  if (message.type !== "send" || !Array.isArray(message.works)) return false;
  await chrome.tabs.sendMessage(scan.tab, { type:"return", id:scan.id, works:message.works, error:message.error });
  await chrome.storage.session.remove(key(tab));
  await chrome.tabs.update(scan.tab, {active:true});
  return true;
}
chrome.runtime.onMessage.addListener((message,sender,respond)=>{
  route(message,sender).then(respond,()=>respond(false));
  return true;
});
chrome.tabs.onRemoved.addListener(async tab=>{
  const scan = (await chrome.storage.session.get(key(tab)))[key(tab)];
  if (!scan) return;
  await chrome.storage.session.remove(key(tab));
  if (Date.now()<scan.until) await chrome.tabs.sendMessage(scan.tab,{
    type:"return", id:scan.id, error:"已关闭收藏页，本次没有更新。"
  }).catch(()=>{});
});
