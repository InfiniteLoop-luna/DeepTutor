import { useEffect, useMemo, useRef, useState } from "react";
import { CheckCircle2, Download, Laptop, QrCode, RefreshCw, ShieldCheck } from "lucide-react";
import { textbookNodes } from "./curriculum";
import { displayTags } from "./questions";
import { TopBar } from "./shared";
import { applySync, previewSync, type Preview } from "./sync/client";
import { available, connection, disconnect, getProfile, pair, type Profile } from "./sync/device";
import type { Scope } from "./sync/protocol";
import type { Change, StudyData, StudyStore } from "./study";

function label({ subject, personal }: Scope) {
  return (textbookNodes.get(subject)?.title || subject || "全部学科") + (personal ? " · 含个人批改" : " · 不含个人批改");
}

function bytesLabel(bytes: number) {
  if (bytes < 1048576) return Math.ceil(bytes / 1024) + " KiB";
  return (bytes / 1048576).toFixed(2) + " MiB";
}

export function SyncView({ data, store, save, back }: {
  data: StudyData; store: StudyStore; save: (change: Change) => Promise<boolean>; back: () => void;
}) {
  const [device, setDevice] = useState<Profile>();
  const [code, setCode] = useState<{ digits: string; origin: string; scope: Scope }>();
  const [plan, setPlan] = useState<Preview>();
  const [choices, setChoices] = useState<Record<string, string>>({});
  const [status, setStatus] = useState("读取配对信息…");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const running = useRef<AbortController | null>(null);
  const previous = data.sync?.bank ? data.sync : undefined;

  useEffect(() => {
    let active = true;
    getProfile().then(result => { if (active) setDevice(result); })
      .catch(e => { if (active) setError(e.message); }).finally(() => { if (active) setStatus(""); });
    return () => { active = false; running.current?.abort(); };
  }, []);

  async function run(title: string, work: (signal: AbortSignal) => Promise<void>) {
    if (running.current) return;
    const controller = running.current = new AbortController();
    setMessage("");
    setError("");
    setStatus(title);
    try { await work(controller.signal); }
    catch (e) {
      if (!controller.signal.aborted) setError((e as Error).message || "未完成同步，请重试。");
    } finally {
      if (controller.signal.aborted) setMessage("已取消，保留原题库。下次将复用已保存的图片。");
      setCode(undefined);
      setStatus("");
      running.current = null;
    }
  }

  async function check(profile: Profile, signal: AbortSignal) {
    setPlan(undefined);
    setChoices({});
    const preview = await previewSync(data, store, connection(profile), { signal, report: setStatus });
    if (signal.aborted) return;
    if (!preview) setMessage("已是最新版本。本机图片完整，无需下载。");
    else setPlan(preview);
  }

  function connect() {
    if (device && !window.confirm("重新配对会替换手机的连接信息。原设备授权可在电脑上撤销，已下载的题目会保留。继续吗？")) return;
    void run("请拍摄电脑上的二维码…", async signal => {
      const paired = await pair(signal, (digits, origin, scope) => {
        setCode({ digits, origin, scope });
        setStatus("等待电脑确认…");
      });
      setCode(undefined);
      if (!paired) return;
      setDevice(paired);
      if (!signal.aborted) await check(paired, signal);
    });
  }

  function remove() {
    if (!window.confirm("解除配对后，电脑收到撤销请求时会清除这台手机发过的汇总。本机题目、图片和学习记录会保留。继续吗？")) return;
    void run("正在解除配对…", async () => {
      const revoked = await disconnect();
      setDevice(undefined);
      setMessage(revoked ? "已解除配对。" : "本机已解除配对。请在电脑的设备列表撤销原授权。");
    });
  }

  function commit() {
    if (!plan || !device) return;
    if (plan.switching && !window.confirm("切换到另一个题库？原有题目与记录将保留在手机上，原来源将停止更新。")) return;
    if ((!plan.count || plan.removed >= Math.max(5, (previous?.count ?? 0) / 5)) &&
        !window.confirm("电脑题库为空或移除的题目较多。请确认选择了正确的工作区。仍要保存吗？")) return;
    void run("准备保存…", async signal => {
      try {
        const r = await applySync(plan, choices, store, connection(device), save, { signal, report: setStatus });
        setMessage(`已保存到本机。新增 ${r.added} 题，复用 ${r.reused} 题，更新 ${r.updated} 题，修订 ${r.revised} 题。`);
      } finally { setPlan(undefined); }
    });
  }

  const preview = useMemo(() => plan?.prepare(choices), [plan, choices]);
  const idle = available && !status && !plan;
  return <>
    <TopBar title="同步题库" back={() => { if (!running.current) back(); }}/>
    <div className="stack sync-view">
      <section className="panel stack">
        <div className="row"><Laptop size={25}/><div className="grow">
          <h2>{device ? new URL(device.origin).hostname : "从电脑下载题库"}</h2>
          <p className="muted">{device ? label(device.scope) : "题目、课本章节、图片和已有 AI 资料"}</p>
        </div></div>
        {device && <small>设备编号 {device.id}</small>}
        {previous && <p className="muted">上次保存 {new Date(previous.saved).toLocaleString("zh-CN")} · 当时同步范围共 {previous.count} 题</p>}
        {!device && !code && <>
          <ol>
            <li>让 iPhone 和电脑连接同一个局域网。</li>
            <li>在电脑的 DeepTutor 目录双击 <b>sync-ios-bank.bat</b>，选择网卡并生成配对码。</li>
            <li>用 App 拍下二维码，在电脑核对并确认数字。</li>
          </ol>
          {!available && <p className="muted">请使用 iPhone App 扫码。浏览器预览可通过「导入离线题库」读取文件。</p>}
        </>}
        {idle && (device ?
          <button className="primary full" onClick={() => void run("正在检查…", s => check(device, s))}>
            <RefreshCw size={18}/>立即同步</button> :
          <button className="primary full" onClick={connect}><QrCode size={19}/>扫码连接</button>)}
        {code && <div className="pair-code">
          <p>请在电脑上核对并确认</p>
          <strong>{code.digits}</strong>
          <p>{new URL(code.origin).hostname} · {label(code.scope)}</p>
        </div>}
        {status && <div role="status" className="row">
          <span className="grow">{status}</span>
          {running.current && status !== "正在保存题库…" && status !== "正在解除配对…" &&
            <button className="link" onClick={() => { running.current?.abort(); setStatus("正在取消…"); }}>取消</button>}
        </div>}
        {message && <p className="saved" role="status"><CheckCircle2 size={17}/>{message}</p>}
        {error && <p className="error" role="alert">{error}<br/>已保存的题目仍可离线使用。</p>}
      </section>

      {plan && preview && !status && <section className="panel stack">
        <h2>本次变化 <small>电脑共 {plan.count} 题</small></h2>
        <div className="stats">
          <div><b>{preview.added}</b>新增</div><div><b>{preview.reused}</b>复用</div>
          <div><b>{preview.updated}</b>更新</div><div><b>{preview.revised}</b>修订</div>
        </div>
        <p>{plan.missing.length ? `需下载 ${plan.missing.length} 张图片，约 ${bytesLabel(plan.bytes)}` : "无需下载图片"}
          {plan.catalogChanged && " · 更新课本目录"}</p>
        {plan.switching && <p>当前连接的是另一份题库。切换后原题保留在本机，停止跟随原电脑更新。</p>}
        {preview.revised > 0 && <p>题干、图片或答案有改动。旧题和原来的判分会保留在「历史版本」。
          {preview.ongoing > 0 && "进行中的练习仍使用旧题。"}</p>}
        {plan.removed > 0 && <p>来源已移除 {plan.removed} 题，仍保留在手机的「仅本机」中。</p>}
        {preview.restored > 0 && <p>电脑已恢复 {preview.restored} 题，将继续更新。</p>}
        {plan.choices.length > 0 && <p>以下题目与本机内容相同，可选择关联。默认保留两份。</p>}
        {plan.choices.map(c => <label className="stack" key={c.id}>
          <span>#{c.id}　{c.question.question.slice(0, 70)}</span>
          <select value={choices[c.id] ?? ""} onChange={e => setChoices({ ...choices, [c.id]: e.target.value })}>
            <option value="">保留两份</option>
            {c.options.map((q, i) => <option key={q.id} value={q.id}
              disabled={choices[c.id] !== q.id && Object.values(choices).includes(q.id)}>
              关联本机第 {i + 1} 条 · {displayTags(q).join(" / ") || q.id.slice(0, 6)}</option>)}
          </select>
        </label>)}
        <button className="primary full" onClick={commit}><Download size={18}/>保存到本机</button>
        <button className="link" onClick={() => setPlan(undefined)}>暂不保存</button>
      </section>}

      {idle && device && <>
        {previous?.bank === device.bank && <section className="panel preferences">
          <label className="row">打开题库时检查更新
            <input type="checkbox" checked={previous.autoCheck ?? false} onChange={e =>
              void save({ sync: { ...previous, autoCheck: e.target.checked } })}/>
          </label>
          <p>仅在前台使用 Wi-Fi 时检查，每 15 分钟最多一次。确认后才保存。</p>
        </section>}
        <div className="row pair-actions"><button className="link" onClick={connect}>重新扫码配对</button>
          <button className="link" onClick={remove}>解除配对</button></div>
      </>}
      <div className="row"><ShieldCheck size={18}/><p className="muted grow">
        下载题库不会上传作答、笔记或密钥。只有从「用户管理」手动发送时，配对电脑才会收到复习汇总。两位用户共享下载的题库和电脑提供的批改。换机前请分别备份。
      </p></div>
    </div>
  </>;
}
