import { useEffect, useMemo, useRef, useState } from "react";
import { BookOpen, CalendarDays, ChartColumn, House, NotebookPen, X } from "lucide-react";
import { Home } from "./Home";
import { History, initialFilters, Library } from "./Library";
import { Add } from "./Add";
import { Detail, Practice, Summary } from "./Practice";
import { BackupView } from "./BackupView";
import { SyncView } from "./SyncView";
import { LearnersView, UserButton } from "./LearnersView";
import { LoginView } from "./LoginView";
import { installCatalog } from "./curriculum";
import { hasChanges } from "./sync/client";
import { connection, getProfile } from "./sync/device";
import { Review, useClock, WeeklyActivity } from "./Review";
import { reviewQueue, reviewStates } from "./scheduler";
import { PhotoReader } from "./Photo";
import { AISettings, type HelpProps } from "./StudyAI";
import { displayLabel, type Question } from "./questions";
import { applyChange, choose, currentId, currentUser, dailySet, effectiveNotes, latestAnswers, next, selectUser, selfAssess, start, submit,
  UserChangedError, type Attempt, type Change, type StudyData, type StudyStore } from "./study";
import { examples } from "./samples";

const tabs = [
  { id: "home", label: "学习", Icon: House },
  { id: "bank", label: "题库", Icon: BookOpen },
  { id: "review", label: "复习", Icon: CalendarDays },
  { id: "mistakes", label: "错题本", Icon: NotebookPen },
  { id: "history", label: "记录", Icon: ChartColumn },
] as const;

type Tab = typeof tabs[number]["id"];
type Screen =
  | { type: "add" | "practice" | "backup" | "sync" | "users" }
  | { type: "detail"; q: Question; attempt?: Attempt }
  | { type: "summary"; attempts: Attempt[] };

type LoginStep = "choose" | "password";

export function App({ store, initial }: { store: StudyStore; initial: StudyData }) {
  const [data, setData] = useState(initial);
  const [login, setLogin] = useState<LoginStep | null>("choose");
  if (login) {
    return <LoginView store={store} data={data} promptAdmin={login === "password"} onSuccess={selected => {
      setData(selected);
      setLogin(null);
    }}/>;
  }
  return <Workspace key={currentUser(data)} store={store} data={data} exit={setLogin}
    onSave={change => setData(previous => applyChange(previous, change))}/>;
}

function Workspace({ store, data, exit, onSave }: {
  store: StudyStore; data: StudyData; exit: (step: LoginStep) => void; onSave: (change: Change) => void;
}) {
  const [tab, setTab] = useState<Tab>("home");
  const [filters, setFilters] = useState(initialFilters);
  const [screen, setScreen] = useState<Screen | null>(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const saving = useRef(false);

  const { round, attempts, showExamples } = data;
  const user = currentUser(data);
  const users = <UserButton user={user} open={() => setScreen({ type: "users" })}/>;
  const archived = useMemo(() => new Set(data.sync?.archived), [data.sync]);
  const past = useMemo(() => data.questions.filter(q => archived.has(q.id)).reverse(), [data.questions, archived]);
  const removed = useMemo(() => new Set(Object.values(data.sync?.links ?? {}).filter(l => l.removed).map(l => l.local)), [data.sync]);
  const questions = useMemo(() => data.questions.filter(q => !archived.has(q.id)).reverse().concat(showExamples ? examples : []),
    [data.questions, archived, showExamples]);
  const states = useMemo(() => reviewStates(attempts), [attempts]);
  const queue = useMemo(() => reviewQueue(questions, states), [questions, states]);
  const today = useClock(queue);
  const due = queue.filter(item => item.due <= today.getTime()).length;
  const byId = new Map([...data.questions, ...examples].map(q => [q.id, q]));
  const latest = latestAnswers(attempts);
  const missed = new Set(attempts.filter(a => a.result !== "correct").map(a => a.questionId));
  const mistakes = questions.filter(q => missed.has(q.id));
  const pending = mistakes.filter(q => latest.get(q.id)?.result !== "correct");

  useEffect(() => {
    window.scrollTo(0, 0);
  }, [tab, screen, round?.index]);
  useEffect(() => {
    if (!message) return;
    const timer = window.setTimeout(() => setMessage(""), 4500);
    return () => clearTimeout(timer);
  }, [message]);
  useEffect(() => {
    if (tab !== "bank" || screen || !data.sync?.autoCheck) return;
    let active = true;
    async function check() {
      if (document.visibilityState !== "visible") return;
      const device = await getProfile();
      if (!active || !device?.wifi || device.bank !== data.sync?.bank) return;
      const key = "bankCheck:" + device.id;
      if (Date.now() - Number(localStorage.getItem(key)) < 900000) return;
      localStorage.setItem(key, String(Date.now()));
      if (await hasChanges(data, connection(device)) && active) setMessage("电脑题库有更新，点「同步」查看。");
    }
    const onVisible = () => void check().catch(() => { /* Offline use is expected. */ });
    onVisible();
    document.addEventListener("visibilitychange", onVisible);
    return () => { active = false; document.removeEventListener("visibilitychange", onVisible); };
  }, [data, tab, screen]);

  async function save(change: Change, onSuccess?: () => void) {
    if (saving.current) return false;
    if (change.select?.active === "admin") {
      exit("password");
      return false;
    }
    saving.current = true;
    setBusy(true);
    try {
      await store.commit({ userVersion: data.users?.version ?? 0, ...change });
      if (change.sync) installCatalog(change.sync.catalog);
      onSave(change);
      onSuccess?.();
      return true;
    } catch (error) {
      console.error("Study write failed", error);
      setMessage(error instanceof UserChangedError ? error.message : "保存失败，已保留上次进度。请检查本机空间后重试。");
      return false;
    } finally {
      saving.current = false;
      setBusy(false);
    }
  }

  function help(q: Question): HelpProps {
    return { note: data.notes?.[q.id], computer: data.sync?.notes[q.id],
      saveNote: value => save({ notes: { [q.id]: value } }) };
  }

  function navigate(to: Tab) {
    setScreen(null);
    if (tab !== to || screen?.type === "add") setFilters(initialFilters);
    setTab(to);
  }
  const home = () => navigate("home");
  const back = () => { if (!saving.current) setScreen(null); };
  const add = () => setScreen({ type: "add" });
  const open = (q: Question, attempt?: Attempt) => setScreen({ type: "detail", q, attempt });
  const enter = () => setScreen({ type: "practice" });

  function practice(title: string, list: Question[]) {
    if (round) {
      if (displayLabel(round.title) === title && round.ids.length === list.length &&
          round.ids.every((id, i) => id === list[i].id)) return enter();
      if (!window.confirm("开始新练习会结束当前一轮，已提交的作答会保留。继续吗？")) return;
    }
    void save({ round: start(title, list) }, enter);
  }

  function currentScreen() {
    if (screen?.type === "users") {
      return <LearnersView data={data} questions={questions} byId={byId} today={today} busy={busy} back={back}
        pair={() => setScreen({ type: "sync" })} logout={() => exit("choose")}
        switchUser={transfer => {
          if (user === "zmx") exit("password");
          else void save(selectUser(data, "zmx", transfer));
        }}/>;
    }
    if (screen?.type === "sync") {
      return <SyncView data={data} store={store} back={back}
        save={change => save(change, () => setFilters(initialFilters))}/>;
    }
    if (screen?.type === "add") {
      return <Add back={back} existing={data.questions} save={(items, photos) => {
        void save({ questions: items, photos }, () => {
          navigate("bank");
          setMessage("已保存 " + items.length + " 道题到本机");
        });
      }} />;
    }
    if (screen?.type === "backup") {
      return <BackupView data={data} readPhoto={store.readPhoto} back={back} saving={busy}
        restore={change => void save(change, () => {
          navigate("history");
          setMessage("已合并备份，新增 " + (change.questions?.length ?? 0) + " 题、" +
            (change.history?.added.length ?? 0) + " 条作答" +
            (change.notes ? "，补全 " + Object.keys(change.notes).length + " 题的 AI 资料" : ""));
        })}/>;
    }
    if (screen?.type === "detail") {
      return <Detail {...screen} {...help(screen.q)} back={back} practice={() => practice("单题练习", [screen.q])} />;
    }
    if (screen?.type === "practice" && round) {
      const q = byId.get(round.ids[round.index]);
      if (!q) return <div className="empty">
        <p>当前题目不可用。可结束本轮并保留已提交的作答。</p>
        <button className="primary" onClick={() => void save({ round: null }, home)}>结束本轮</button>
      </div>;
      const id = currentId(round);
      const graded = attempts.find(a => a.id === id);
      return <Practice q={q} {...help(q)} user={user} round={round} attempt={graded} busy={busy} back={back} due={states.get(q.id)?.due}
        select={key => void save({ round: choose(round, q, key) })}
        assess={correct => void save(selfAssess(round, q, correct))}
        advance={() => {
          if (!graded && q.question_type === "short_answer") return void save({ round: { ...round, revealed: true } });
          if (!graded) return void save(submit(round, q));
          const following = next(round);
          void save({ round: following }, () => {
            if (!following) setScreen({
              type: "summary",
              attempts: attempts.filter(a => a.id.startsWith(round.id + "/")),
            });
          });
        }}
      />;
    }
    if (screen?.type === "summary") {
      return <Summary attempts={screen.attempts} home={home}
        retry={wrong => practice("错题重练", wrong.map(a => byId.get(a.questionId)!))} />;
    }
    if (tab === "review") {
      return <Review queue={queue} today={today} latest={latest} practice={practice} open={open} home={home}/>;
    }
    if (tab === "history") {
      return <History users={users} data={data} byId={byId} open={open}
        backup={() => setScreen({ type: "backup" })}
        toggle={() => void save({ showExamples: !showExamples })}>
        <WeeklyActivity attempts={attempts} today={today}/>
        <AISettings/>
      </History>;
    }
    if (tab !== "home") {
      return <Library key={tab} items={tab === "bank" ? questions : mistakes} notes={effectiveNotes(data)}
        sync={() => setScreen({ type: "sync" })} archived={past} removed={removed}
        filters={filters} change={setFilters}
        mistakes={tab === "mistakes"} latest={latest} pending={pending}
        practice={practice} add={add} home={home} open={open} backup={() => setScreen({ type: "backup" })}/>;
    }
    return <Home questions={questions} attempts={attempts} latest={latest} round={round}
      today={today} due={due} calendar={() => navigate("review")}
      mistakes={pending.length} add={add} practice={practice} bank={() => navigate("bank")}
      users={users} review={() => navigate("mistakes")}
      resume={() => round ? enter() : practice("今日练习", dailySet(questions, attempts))} />;
  }

  return <PhotoReader.Provider value={store.readPhoto}><main aria-busy={busy}>
    {currentScreen()}
    {!screen && <nav aria-label="主导航">
      {tabs.map(({ id, label, Icon }) => <button key={id} aria-current={id === tab ? "page" : undefined}
        onClick={() => navigate(id)}>
        <Icon size={23} strokeWidth={id === tab ? 2.35 : 1.85} />
        {label}
        {id === "mistakes" && pending.length > 0 && <i />}
        {id === "review" && due > 0 && <i />}
      </button>)}
    </nav>}
    {message && <button className="toast" role="alert" onClick={() => setMessage("")}>{message}<X size={16}/></button>}
  </main></PhotoReader.Provider>;
}
