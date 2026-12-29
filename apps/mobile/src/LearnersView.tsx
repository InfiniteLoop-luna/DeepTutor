import { useEffect, useMemo, useState } from "react";
import { ArrowRightLeft, ChevronDown, LogOut, MonitorUp, UserRound } from "lucide-react";
import { WeeklyActivity } from "./Review";
import { learnerReport, sendReport } from "./learnerReport";
import { canAssignToZmx, currentUser, progressOf, type Learner, type StudyData } from "./study";
import { displayLabel, type Question } from "./questions";
import { Content, resultName, TopBar } from "./shared";
import { available, connection, getProfile, type Profile } from "./sync/device";

export function UserButton({ user, open }: { user: Learner; open: () => void }) {
  return <button className="user-button" onClick={open} aria-label={"用户管理，当前用户 " + user}>
    <UserRound size={16}/>{user}<ChevronDown size={14}/>
  </button>;
}

const dateTime = (at: number) => new Date(at).toLocaleString("zh-CN", {
  month: "long", day: "numeric", hour: "2-digit", minute: "2-digit",
});

export function LearnersView({ data, questions, byId, today, busy, back, switchUser, logout, pair }: {
  data: StudyData; questions: Question[]; today: Date; busy: boolean; back: () => void;
  byId: Map<string, Question>;
  switchUser: (transfer?: boolean) => void; logout: () => void; pair: () => void;
}) {
  const active = currentUser(data);
  const target = active === "admin" ? "zmx" : "admin";
  const [view, setView] = useState<Learner>("zmx");
  const [sending, setSending] = useState(false);
  const [device, setDevice] = useState<Profile>();
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [limit, setLimit] = useState(5);
  const [recentLimit, setRecentLimit] = useState(5);
  const disabled = busy || sending;
  const progress = useMemo(() => progressOf(data, view), [view, data]);
  const { report, reviews, due, latest, next } = useMemo(
    () => learnerReport(view, progress.attempts, questions, today), [progress, questions, today, view]);
  const recent = report.week.reduce((sum, day) => sum + day.reviews, 0);
  const answers = report.week.reduce((sum, day) => sum + day.answers, 0);
  const correct = report.week.reduce((sum, day) => sum + day.correct, 0);

  useEffect(() => {
    getProfile().then(setDevice).catch(() => setError("无法读取配对信息，请检查题库同步设置。"));
  }, []);

  function transfer() {
    if (window.confirm("将 admin 的全部作答、未完成练习和个人 AI 笔记转给 zmx？转交后 admin 将从空白记录开始，电脑已收到的汇总需另行更新。")) {
      switchUser(true);
    }
  }

  async function send() {
    if (!device || disabled) return;
    setStatus("");
    setError("");
    setSending(true);
    try {
      const current = await getProfile();
      if (current?.id !== device.id) throw new Error("配对信息已变化，请重新打开用户管理。");
      const fresh = learnerReport(view, progress.attempts, questions, new Date()).report;
      await sendReport(connection(device), fresh);
      setStatus("电脑已收到 " + view + " 的汇总 · " + dateTime(fresh.generatedAt));
    } catch (e) {
      setError((e instanceof Error ? e.message : "发送失败。") + " 请确认电脑同步窗口已打开，两端连接同一局域网。");
    } finally {
      setSending(false);
    }
  }

  return <div className="learners">
    <TopBar title="用户管理" back={() => { if (!disabled) back(); }}/>
    <section className="panel account">
      <div className="row">
        <span className="icon blue"><UserRound size={21}/></span>
        <div className="grow"><small>当前用户</small><h2>{active}</h2></div>
        <button className="link" disabled={disabled} onClick={() => switchUser()}>
          <ArrowRightLeft size={15}/>切换到 {target}
        </button>
      </div>
      <p className="muted">两人共享题库，作答、复习进度和个人 AI 笔记分别保存在本机。</p>
      {canAssignToZmx(data) && <button className="link" disabled={disabled} onClick={transfer}>
        将 admin 的全部学习记录转给 zmx
      </button>}
      <button className="link logout" disabled={disabled} onClick={logout}><LogOut size={16}/>退出登录</button>
    </section>
    <div className="section-title">
      <h2>复习情况</h2>
      {active === "admin" && <div className="user-tabs" role="group" aria-label="查看用户">
        {(["zmx", "admin"] as const).map(name => <button key={name} aria-pressed={view === name}
          disabled={disabled} onClick={() => { setView(name); setStatus(""); setError(""); setLimit(5); setRecentLimit(5); }}>{name}</button>)}
      </div>}
    </div>
    <section className="panel user-overview">
      <div className="row"><h3>{view}</h3><small>{report.lastAt === null ? "还没有作答" : "最近作答 " + dateTime(report.lastAt)}</small></div>
      <div className="stats">
        <div><b>{report.due}</b>已到期</div>
        <div><b>{report.overdue}</b>其中逾期</div>
        <div><b>{report.pending}</b>待重练</div>
      </div>
      <div className="stats">
        <div><b>{report.week[6].reviews}</b>今日复习</div>
        <div><b>{recent}</b>七天复习</div>
        <div><b>{recent ? Math.round(correct / recent * 100) + "%" : "—"}</b>复习正确率</div>
      </div>
      <p className="muted">累计作答 {report.total} 次，近七天作答 {answers} 次。每道题从第二次作答起计为复习，正确率按近七天的复习次数计算。</p>
      {progress.round && <p className="muted">未完成 · {displayLabel(progress.round.title)} · 第 {progress.round.index + 1} / {progress.round.ids.length} 题</p>}
      {next && <p className="muted">下一次到期 · {dateTime(next.due)}</p>}
    </section>
    <WeeklyActivity attempts={reviews} today={today} reviews/>
    <section className="panel report-send">
      {device ? <>
        <button className="primary full" disabled={disabled} onClick={() => void send()}>
          <MonitorUp size={18}/>{sending ? "正在发送…" : "发送 " + view + " 的汇总到电脑"}
        </button>
        <p className="muted">发送至 {new URL(device.origin).hostname}，仅包含用户名、时间和统计数字。每次点击更新电脑上的汇总。</p>
      </> : <>
        <h3>在电脑查看汇总</h3>
        <p className="muted">{available ? "先配对电脑，再回到这里手动发送。" : "请在 iPhone App 中配对电脑并手动发送汇总。"}</p>
        {available && <button className="link" disabled={disabled} onClick={pair}>前往题库同步</button>}
      </>}
      {status && <p className="saved" role="status">{status}</p>}
      {error && <p className="error" role="alert">{error}</p>}
    </section>
    <div className="section-title"><h2>到期题目</h2><span>{due.length} 题</span></div>
    {!due.length && <p className="muted">当前没有到期题目。</p>}
    {due.slice(0, limit).map(({ q, due: at }) => <section className="panel due-question" key={q.id}>
      <small>{dateTime(at)} 到期 · 上次{resultName[latest.get(q.id)!.result]}</small>
      <p><Content text={q.question}/></p>
    </section>)}
    {due.length > limit && <button className="link full" onClick={() => setLimit(limit + 10)}>查看更多到期题目</button>}
    <div className="section-title"><h2>最近复习</h2><span>{reviews.length} 次</span></div>
    {!reviews.length && <p className="muted">还没有重复作答的题目。</p>}
    {reviews.slice(-recentLimit).reverse().map(attempt => <section className="panel due-question" key={attempt.id}>
      <small>{dateTime(attempt.at)} · {resultName[attempt.result]}</small>
      <p><Content text={byId.get(attempt.questionId)?.question ?? "题目已不可用"}/></p>
    </section>)}
    {reviews.length > recentLimit && <button className="link full" onClick={() => setRecentLimit(recentLimit + 10)}>查看更多复习</button>}
  </div>;
}
