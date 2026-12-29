import type { ReactNode } from "react";
import { ArrowRight, Atom, BookOpen, Calculator, CalendarDays, ChevronRight, Languages, ListRestart, Plus, Play } from "lucide-react";
import art from "./notebook.svg";
import { displayLabel, fallbackGroup, type Question } from "./questions";
import { textbookFor, textbookSubject } from "./curriculum";
import type { Attempt, Round } from "./study";

const subjectIcons = { 数学: Calculator, 物理: Atom, 英语: Languages };
const goal = 5;

interface HomeProps {
  today: Date;
  due: number;
  calendar: () => void;
  questions: Question[];
  attempts: Attempt[];
  latest: Map<string, Attempt>;
  round: Round | null;
  mistakes: number;
  resume: () => void;
  practice: (title: string, items: Question[]) => void;
  add: () => void;
  bank: () => void;
  review: () => void;
  users: ReactNode;
}

export function Home({ questions, attempts, latest, round, mistakes, resume, practice, add, bank, review,
  users, today, due, calendar }: HomeProps) {
  const done = attempts.filter(a => new Date(a.at).toDateString() === today.toDateString()).length;
  const groups = new Map<string, Question[]>();
  for (const q of questions) {
    const node = textbookFor(q);
    const subject = node ? textbookSubject(node) : fallbackGroup(q);
    if (!groups.has(subject)) groups.set(subject, []);
    groups.get(subject)!.push(q);
  }
  return <>
    <header className="brand">
      <img src="/logo.png" alt="" width="33" height="33" />
      DeepTutor
      {users}
    </header>
    <div className="heading">
      <h1>今日学习</h1>
      <time>{today.toLocaleDateString("zh-CN", { month: "long", day: "numeric", weekday: "short" })}</time>
    </div>
    <section className="hero">
      <img src={art} alt="" className="hero-art" />
      <div className="hero-copy">
        <p>{done < goal ? "今日已练" : "今日目标已完成"}</p>
        <div className="count"><strong>{done}</strong> / {goal} 题</div>
        <div className="track"><span style={{ width: Math.min(done * 100 / goal, 100) + "%" }} /></div>
        <button className="primary" onClick={round || questions.length ? resume : add}>
          {round ? "继续练习" : questions.length ? (done >= goal ? "再练一组" : "开始练习") : "添加题目"}
          <ArrowRight size={18} />
        </button>
      </div>
      {round && <p className="resume-label">{displayLabel(round.title)} · 第 {round.index + 1} / {round.ids.length} 题</p>}
    </section>
    {due > 0 && <button className="panel row reminder full" onClick={calendar}>
      <CalendarDays size={19}/><span className="grow">{due} 道题已到复习时间</span>去复习<ChevronRight size={16}/>
    </button>}
    <div className="shortcuts">
      <button className="panel" onClick={review}>
        <span className="icon orange"><ListRestart /></span>
        <span><b>错题重练</b><small>{mistakes ? mistakes + " 道待练" : "暂无待练"}</small></span>
      </button>
      <button className="panel" onClick={add}>
        <span className="icon blue"><Plus /></span>
        <span><b>添加题目</b><small>拍照或录入</small></span>
      </button>
    </div>
    <div className="section-title"><h2>分组练习</h2><button className="link" onClick={bank}>全部题库<ChevronRight size={15}/></button></div>
    <section className="panel groups">
      {!groups.size && <p>添加题目后，可按课本学科或自定义标签分组练习。</p>}
      {[...groups].map(([name, items], index) => {
        const Icon = Object.keys(subjectIcons).includes(name) ? subjectIcons[name as keyof typeof subjectIcons] : BookOpen;
        const practiced = items.filter(q => latest.has(q.id)).length;
        return <button className="row" key={name} onClick={() => practice(name, items)}>
          <span className={"icon " + ["blue", "purple", "mint"][index % 3]}><Icon /></span>
          <span className="grow"><b>{name}</b><small>已练 {practiced} / {items.length} 题</small></span>
          <span className="play"><Play size={14} fill="currentColor" /></span>
        </button>;
      })}
    </section>
  </>;
}
