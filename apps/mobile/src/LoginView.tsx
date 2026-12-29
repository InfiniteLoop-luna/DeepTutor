import { useEffect, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, GraduationCap, LockKeyhole, ShieldCheck } from "lucide-react";
import { signIn } from "./login";
import art from "./notebook.svg";
import { UserChangedError, type Learner, type StudyData, type StudyStore } from "./study";

export function LoginView({ store, data, promptAdmin, onSuccess }: {
  store: StudyStore; data: StudyData; promptAdmin: boolean; onSuccess: (data: StudyData) => void;
}) {
  const [asking, setAsking] = useState(promptAdmin);
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => { window.scrollTo(0, 0); }, [asking]);

  function showPassword(open: boolean) {
    setPassword("");
    setError("");
    setAsking(open);
  }

  async function enter(user: Learner) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const selected = await signIn(store, data, user, password);
      if (selected) return onSuccess(selected);
      setPassword("");
      setError("密码不正确，请重试。");
      input.current?.focus();
    } catch (reason) {
      setError(reason instanceof UserChangedError ? reason.message : "无法打开本机学习记录，请重试。");
    } finally {
      setBusy(false);
    }
  }

  return <main className="login" aria-busy={busy}>
    {asking ? <>
      <button className="link" disabled={busy} onClick={() => showPassword(false)}>
        <ChevronLeft size={18}/>返回选择用户
      </button>
      <form className="login-form" onSubmit={event => { event.preventDefault(); void enter("admin"); }}>
        <span className="icon blue"><ShieldCheck/></span>
        <h1>管理员登录</h1>
        <label htmlFor="admin-password">admin 的密码</label>
        <input id="admin-password" ref={input} type="password" value={password} required maxLength={128}
          autoCapitalize="none" autoCorrect="off" spellCheck={false} autoComplete="off" autoFocus
          readOnly={busy} placeholder="请输入密码" enterKeyHint="go"
          onChange={event => { setPassword(event.target.value); setError(""); }}/>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary full" disabled={busy || !password} type="submit">
          {busy ? "登录中…" : "登录"}
        </button>
      </form>
    </> : <>
      <header className="brand"><img src="/logo.png" alt="" width="33" height="33"/>DeepTutor</header>
      <section className="login-choices">
        <img className="login-art" src={art} alt=""/>
        <h1>选择用户</h1>
        <p className="muted">每个人的学习进度都会单独保存在本机</p>
        <button className="row panel full" aria-label="zmx，学生，免密登录" disabled={busy} onClick={() => void enter("zmx")}>
          <span className="icon mint"><GraduationCap/></span>
          <span className="grow"><strong>zmx</strong><small>{busy ? "登录中…" : "学生 · 免密登录"}</small></span>
          <ChevronRight size={20}/>
        </button>
        <button className="row panel full" aria-label="admin，管理员，密码登录" disabled={busy} onClick={() => showPassword(true)}>
          <span className="icon blue"><ShieldCheck/></span>
          <span className="grow"><strong>admin</strong><small>管理员 · 密码登录</small></span>
          <LockKeyhole size={18}/>
        </button>
        {error && <p className="error" role="alert">{error}</p>}
      </section>
    </>}
  </main>;
}
