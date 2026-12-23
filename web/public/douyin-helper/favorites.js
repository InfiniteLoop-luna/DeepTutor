// Work only in the tab opened by the local question bank. Read rendered links, not the Douyin API.
async function attach() {
  if (!await chrome.runtime.sendMessage({type:"ready"})) return;
  const host = document.createElement("div");
  host.style.cssText = "position:fixed;z-index:2147483647;right:24px;bottom:28px;width:min(350px,90vw);";
  const root=host.attachShadow({mode:"closed"});
  const panel=document.createElement("div");
  panel.style.cssText="font:14px/1.6 system-ui;color:#20252d;background:white;border-radius:16px;padding:18px;box-shadow:0 5px 40px #0004";
  const status=document.createElement("p");
  const title=document.createElement("strong");
  title.textContent="DeepTutor · 高中数学";
  const send=document.createElement("button");
  const cancel=document.createElement("button");
  send.style.cssText=cancel.style.cssText="border:0;border-radius:8px;padding:9px 12px;cursor:pointer;margin-right:6px";
  send.style.background="#115e59";
  send.style.color="white";
  cancel.textContent="取消";
  panel.append(title,status,send,cancel);
  root.append(panel);
  document.body.append(host);
  const works = new Map();
  function scan(){
    const page = document.querySelector("main, [role=main]") || document.body;
    const favorite = location.pathname === "/user/self" && (
      new URLSearchParams(location.search).get("showTab")==="collection" ||
      [...page.querySelectorAll('[aria-selected="true"],[data-state="active"]')].some(el=>/收藏/.test(el.innerText))
    );
    const login = [...document.querySelectorAll('[role="dialog"],[class*="login-mask"],[class*="login-modal"]')]
      .some(el=>el.getClientRects().length && /扫码登录|手机号登录|登录后/.test(el.innerText));
    const text=page.innerText;
    if (!favorite || login || !/收藏夹|全部收藏|我的收藏|收藏的作品|收藏\s*\d/.test(text)) {
      works.clear();
      status.textContent="请登录并打开「收藏 → 全部收藏」。确认看到自己的作品后再发送。";
      send.textContent="等待收藏页";
      send.disabled=true;
      return;
    }
    const active = [...page.querySelectorAll('[role="tabpanel"]')].find(el=>el.getClientRects().length && !el.hidden);
    for(const a of (active || page).querySelectorAll("a[href]")){
      if(!a.getClientRects().length || a.closest("aside,nav,header,footer,[role=dialog]")) continue;
      const match=/^\/(video|note)\/(\d{1,24})\/?$/.exec(a.pathname);
      if(!match || a.origin!=="https://www.douyin.com")continue;
      const label = [...new Set([a.getAttribute("title"),a.querySelector("img")?.alt,a.innerText].filter(Boolean))].join(" ").trim();
      if(!label) continue;
      const prior = works.get(match[2]);
      if (!prior || prior.title.length<label.length) works.set(match[2],{video_id:match[2],kind:match[1],title:label.slice(0,1000)});
    }
    status.textContent=works.size
      ?"请确认当前是全部收藏。可向下滚动加载更多，仅发送本页已加载作品的标题和链接到本机题库。"
      :"未读到收藏卡片。请确认已登录并打开全部收藏，或返回题库粘贴作品链接。";
    send.disabled=!works.size;
    send.textContent="发送已加载的 "+works.size+" 个作品";
    send.style.opacity=send.disabled?"0.55":"1";
  }
  scan();
  const timer=setInterval(scan,1200);
  setTimeout(()=>{clearInterval(timer);host.remove()},180000);
  async function finish(event,cancelled){
    if(!event.isTrusted)return;
    scan();
    if(!cancelled && send.disabled)return;
    clearInterval(timer);
    send.disabled=cancel.disabled=true;
    const ok=await chrome.runtime.sendMessage({type:"send",works:cancelled?[]:[...works.values()],
      error:cancelled?"已取消，本次没有更新。":""}).catch(()=>false);
    if(!ok)status.textContent="题库连接已超时。请回到 DeepTutor 重新检查。";
    else host.remove();
  }
  send.onclick=e=>finish(e,false);
  cancel.onclick=e=>finish(e,true);
}
void attach();
