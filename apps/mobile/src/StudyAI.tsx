import { useContext, useEffect, useRef, useState } from "react";
import { CheckCircle2, ChevronDown, Lightbulb, Settings2, Sparkles } from "lucide-react";
import { clearProfile, configure, currentProfile, explain, onPhone, preset, type Mode, type Profile } from "./ai";
import { PhotoReader } from "./Photo";
import type { Question } from "./questions";
import type { StudyNote } from "./study";
import { Content, resultName } from "./shared";

function assessment(text: string) {
  if (text === "partially_correct") return resultName.partial;
  if (text === "correct" || text === "incorrect") return resultName[text];
  return text;
}

function useProfile() {
  const [profile, setProfile] = useState<Profile>();
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState(false);
  useEffect(() => {
    let active = true;
    currentProfile().then(p => { if (active) setProfile(p); })
      .catch(() => { if (active) setError("无法读取 AI 设置，请解锁设备后重试"); })
      .finally(() => { if (active) setLoaded(true); });
    return () => { active = false; };
  }, []);
  return { profile, setProfile, loaded, error, setError, editing, setEditing };
}

function ProfileForm({ state }: { state: ReturnType<typeof useProfile> }) {
  const { profile, setProfile, setEditing, setError } = state;
  const [address, setAddress] = useState((profile ?? preset).endpoint.replace(/\/chat\/completions$/, ""));
  const [model, setModel] = useState((profile ?? preset).model);
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);

  async function save(clear: boolean) {
    setBusy(true);
    setError("");
    try {
      if (clear) {
        await clearProfile();
        setProfile(undefined);
      } else {
        setProfile(await configure({ endpoint: address, model }, key));
      }
      setKey("");
      setEditing(false);
    } catch (e) {
      setError(e instanceof Error && e.message.startsWith("请") ? e.message : "无法更新 AI 设置，请检查设备是否已解锁");
    } finally {
      setBusy(false);
    }
  }
  return <form className="ai-form" autoComplete="off" onSubmit={e => { e.preventDefault(); void save(false); }}>
    <p className="muted">支持 DeepSeek 和兼容 Chat Completions 的服务。只使用你信任的服务地址。</p>
    <label>服务地址<input type="url" required autoCapitalize="off" spellCheck={false}
      value={address} onChange={e => setAddress(e.target.value)}/></label>
    <label>模型名称<input required autoCapitalize="off" spellCheck={false}
      value={model} onChange={e => setModel(e.target.value)}/></label>
    <label>API 密钥<input type="password" required autoComplete="off" autoCapitalize="off" spellCheck={false}
      placeholder={profile ? "修改设置需重新填写" : "粘贴服务商提供的密钥"}
      value={key} onChange={e => setKey(e.target.value)}/></label>
    <p className="muted">{onPhone ? "密钥保存到本机钥匙串，不随学习备份导出。" :
      "预览版只在当前页面内存中保留密钥，刷新后需重新填写。"}保存设置不会发起请求。</p>
    <div className="row">
      <button className="primary grow" type="submit" disabled={busy}>保存设置</button>
      <button className="secondary" type="button" disabled={busy} onClick={() => {
        setError(""); setEditing(false);
      }}>取消</button>
    </div>
    {profile && <button type="button" className="link full" disabled={busy}
      onClick={() => void save(true)}>清除设置和密钥</button>}
  </form>;
}

function Settings({ state }: { state: ReturnType<typeof useProfile> }) {
  return <>
    {state.editing && <ProfileForm state={state}/>}
    {state.error && <p className="error" role="alert">{state.error}</p>}
  </>;
}

export function AISettings() {
  const state = useProfile();
  return <section className="panel ai-card">
    <button className="row ai-entry full" aria-expanded={state.editing} disabled={!state.loaded}
      onClick={() => state.setEditing(!state.editing)}>
      <span className="icon blue"><Sparkles /></span>
      <span className="grow"><b>AI 解析设置</b>
        <small>{state.profile ? state.profile.model + " · " + new URL(state.profile.endpoint).host :
          "配置模型，用于提示和逐步解析"}</small></span>
      <ChevronDown size={19}/>
    </button>
    <Settings state={state}/>
  </section>;
}

export type HelpProps = {
  note?: StudyNote;
  computer?: StudyNote;
  saveNote: (value: StudyNote) => Promise<boolean>;
};

export function StudyAI({ q, note: local, computer, saveNote, stage }: HelpProps & {
  q: Question; stage: "practice" | "detail" | "revealed";
}) {
  const state = useProfile();
  const readPhoto = useContext(PhotoReader);
  const [showComputer, setShowComputer] = useState(false);
  const note = showComputer ? computer : { ...computer, ...local };
  const [withPhoto, setWithPhoto] = useState(false);
  const [error, setError] = useState("");
  const [running, setRunning] = useState<Mode>();
  const [visible, setVisible] = useState<Mode>();
  const [draft, setDraft] = useState<{ mode: Mode; text: string }>();
  const request = useRef<AbortController | null>(null);
  const hintsOnly = stage === "practice";
  const reveal = stage === "revealed";
  const { profile, editing } = state;
  useEffect(() => () => { request.current?.abort(); }, []);

  async function persist(mode: Mode, text: string) {
    setVisible(mode);
    setDraft({ mode, text });
    if (await saveNote({ ...local, [mode]: text })) {
      setShowComputer(false);
      setDraft(undefined);
      setError("");
    } else {
      setError("本次结果还未保存，请重试保存。");
    }
  }

  async function generate(mode: Mode) {
    if (!profile || request.current) return;
    const active = new AbortController();
    request.current = active;
    setRunning(mode);
    setError("");
    try {
      let image;
      if (withPhoto && q.photo) {
        image = await readPhoto?.(q.photo).catch(() => undefined);
        if (!image) throw new Error("无法读取题图，请检查本机图片");
      }
      const text = await explain(profile, q, mode, active.signal, image);
      if (!active.signal.aborted) await persist(mode, text);
    } catch (e) {
      if (!active.signal.aborted) setError((e as Error).message);
    } finally {
      setRunning(undefined);
      setWithPhoto(false);
      request.current = null;
    }
  }

  const hint = draft?.mode === "hint" ? draft.text : note?.hint;
  const solution = draft?.mode === "solution" ? draft.text : note?.solution;
  const showSolution = reveal || visible === "solution";
  const showHint = visible === "hint";
  return <section className="panel ai-card" aria-label="AI 辅导">
    <div className="row ai-title">
      <Sparkles size={19}/><h3 className="grow">{hintsOnly ? "AI 提示" : "AI 解析"}</h3>
      {profile && !running && !editing && <button className="link"
        onClick={() => state.setEditing(true)}><Settings2 size={16}/>模型设置</button>}
    </div>
    {computer && (!hintsOnly || computer.hint) && (local ?
      <button className="link" onClick={() => setShowComputer(!showComputer)}>
        {showComputer ? "返回本机优先" : "仅看电脑同步的资料"}</button> :
      <p className="muted">已从电脑同步，可离线查看</p>)}
    {hint && <button className="link" onClick={() => setVisible(showHint ? undefined : "hint")}>
      <Lightbulb size={16}/>{showHint ? "收起提示" : "查看已存提示"}</button>}
    {showHint && hint && <div className="ai-body"><Content text={hint}/></div>}
    {!hintsOnly && !showSolution && (solution || note?.diagnosis || note?.method) &&
      <button className="link full" onClick={() => setVisible("solution")}>查看已存 AI 学习资料</button>}
    {showSolution && <>
      {note?.diagnosis && <div className="ai-body"><h3>AI 批改与错因</h3><Content text={assessment(note.diagnosis)}/></div>}
      {note?.method && <div className="ai-body"><h3>解题方法</h3><Content text={note.method}/></div>}
      {solution && <div className="ai-body"><h3>逐步解析</h3><Content text={solution}/></div>}
    </>}
    {(showHint && hint || showSolution && (note?.diagnosis || note?.method || solution)) && !draft &&
      <p className="saved"><CheckCircle2 size={15}/>已存本机，可离线查看 · AI 内容请核对</p>}
    <Settings state={state}/>
    {state.loaded && !profile && !editing && <>
      <p className="muted">接入模型后可{hintsOnly ? "获取解题提示" : "生成解题思路、步骤和易错点"}。已有内容可离线查看。</p>
      <button className="secondary full" onClick={() => state.setEditing(true)}>设置 AI 解析</button>
    </>}
    {profile && !editing && !draft && <>
      <p className="muted">{profile.model} · {new URL(profile.endpoint).host}<br/>
        生成时发送本题和选项{!hintsOnly && "，解析另含已有参考答案"}。服务商可能收费。</p>
      {q.photo && <label className="row ai-photo">
        <input type="checkbox" checked={withPhoto} disabled={!!running} onChange={e => setWithPhoto(e.target.checked)}/>
        本次也发送题图（需支持图片的模型）</label>}
      {running ? <div className="row">
        <span className="grow" role="status">正在生成{running === "hint" ? "提示" : "解析"}…</span>
        <button className="link" onClick={() => request.current?.abort()}>取消生成</button>
      </div> : <div className="row ai-buttons">
        <button className="secondary grow" onClick={() => void generate("hint")}>
          <Lightbulb size={17}/>{hint ? "换个提示" : "给我提示"}</button>
        {!hintsOnly && <button className="primary grow" onClick={() => void generate("solution")}>
          {solution ? "重新解析" : "生成解析"}</button>}
      </div>}
    </>}
    {error && <p role="alert" className="error">{error}</p>}
    {!!draft && !running && <button className="secondary full"
      onClick={() => void persist(draft.mode, draft.text)}>重试保存</button>}
  </section>;
}
