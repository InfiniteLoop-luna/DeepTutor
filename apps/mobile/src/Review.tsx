import { useEffect, useState } from "react";
import { CalendarDays, ChevronLeft, ChevronRight, Play } from "lucide-react";
import { dateAt, dayOffset, weeklyStats } from "./scheduler";
import { QuestionRow } from "./Library";
import type { Question } from "./questions";
import type { Attempt } from "./study";

type Entry = { q: Question; due: number };
const weekday = ["日", "一", "二", "三", "四", "五", "六"];
const shortDate = (date: Date) => (date.getMonth() + 1) + "月" + date.getDate() + "日";

export function useClock(queue: Entry[]) {
  const [today, setToday] = useState(() => new Date());
  useEffect(() => {
    const refresh = () => setToday(new Date());
    const now = today.getTime();
    const next = queue.find(entry => entry.due > now);
    const delay = Math.min(60_000 - now % 60_000, (next?.due ?? Infinity) - now);
    const tick = window.setTimeout(refresh, Math.max(1, now + delay - Date.now()));
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.clearTimeout(tick);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [queue, today]);
  return today;
}

export function Review({ queue, today, latest, practice, open, home }: {
  queue: Entry[]; today: Date; latest: Map<string, Attempt>;
  practice: (title: string, items: Question[]) => void;
  open: (question: Question, attempt?: Attempt) => void; home: () => void;
}) {
  const [offset, select] = useState(0);
  const [limit, setLimit] = useState(30);
  const start = Math.floor(offset / 7) * 7;
  const days = Array.from({ length: 7 }, (_, i) => dateAt(today, start + i));
  const groups = new Map<number, Entry[]>();
  for (const item of queue) {
    const key = Math.max(0, dayOffset(item.due, today));
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(item);
  }
  const ready = queue.filter(item => item.due <= today.getTime());
  const entries = groups.get(offset) ?? [];
  const scheduled = [...groups.keys()];
  const next = scheduled.find(day => day > offset);
  const last = scheduled[scheduled.length - 1] ?? 0;
  function jump(day: number) {
    select(day);
    setLimit(30);
  }
  return <>
    <div className="heading">
      <h1>复习计划</h1>
      {offset > 0 && <button className="link" onClick={() => jump(0)}>回到今天</button>}
    </div>
    <section className="panel calendar">
      <div className="row">
        <button className="square" aria-label="前七天" disabled={!start} onClick={() => jump(start - 7)}>
          <ChevronLeft size={20}/>
        </button>
        <b>{shortDate(days[0])} – {shortDate(days[6])}</b>
        <button className="square" aria-label="后七天" disabled={last < start + 7} onClick={() => jump(start + 7)}>
          <ChevronRight size={20}/>
        </button>
      </div>
      <div className="week">
        {days.map((date, i) => {
          const count = groups.get(start + i)?.length ?? 0;
          return <button key={i} aria-pressed={offset === start + i} onClick={() => jump(start + i)}
            aria-label={shortDate(date) + "，" + count + " 道题"}>
            <span>{start + i ? weekday[date.getDay()] : "今"}</span>
            <b>{date.getDate()}</b>
            <small>{count || "·"}</small>
          </button>;
        })}
      </div>
      <p>根据作答结果安排复习，逾期题目计入今天。</p>
    </section>
    <div className="section-title">
      <h2>{offset ? shortDate(dateAt(today, offset)) : "今天"} · {entries.length} 题</h2>
      {!offset && !!ready.length && <button className="link" onClick={() => practice("到期复习", ready.map(item => item.q))}>
        <Play size={15} fill="currentColor"/>复习到期的 {ready.length} 题
      </button>}
    </div>
    <section className="stack">
      {entries.slice(0, limit).map(({ q, due }) => {
        const time = new Date(due).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
        return <QuestionRow key={q.id} q={q} attempt={latest.get(q.id)} open={open}
          dueLabel={due <= today.getTime() ? "已到期" : time + " 复习"} />;
      })}
      {entries.length > limit && <button className="secondary" onClick={() => setLimit(limit + 30)}>加载更多</button>}
    </section>
    {!entries.length && <div className="empty">
      <CalendarDays />
      <h2>{queue.length ? "这一天没有安排" : "还没有复习安排"}</h2>
      {next !== undefined ? <button className="link" onClick={() => jump(next)}>
        查看下一次复习 · {shortDate(dateAt(today, next))}<ChevronRight size={16}/>
      </button> : <>
        <p>完成练习后，下一次复习时间会出现在这里。</p>
        <button className="secondary" onClick={home}>去练习</button>
      </>}
    </div>}
  </>;
}

export function WeeklyActivity({ attempts, today, reviews }: { attempts: Attempt[]; today: Date; reviews?: boolean }) {
  const label = reviews ? "复习" : "作答";
  const days = weeklyStats(attempts, today);
  const max = Math.max(1, ...days.map(day => day.total));
  const total = days.reduce((sum, day) => sum + day.total, 0);
  const right = days.reduce((sum, day) => sum + day.right, 0);
  return <section className="panel weekly">
    <div className="row"><h2>近七天</h2><span>{label} {total} 次 · 答对 {right} 次</span></div>
    <div className="week">
      {days.map(({ date, total, right }, i) => <div key={i} role="img"
        aria-label={shortDate(date) + label + " " + total + " 次，答对 " + right + " 次"}>
        <b>{total}</b>
        <div className="bar" style={{ height: total ? Math.max(3, total / max * 48) : 0 }}>
          <div style={{ height: total ? right / total * 100 + "%" : 0 }} />
        </div>
        <small>{i === 6 ? "今天" : (date.getMonth() + 1) + "/" + date.getDate()}</small>
      </div>)}
    </div>
    <div className="legend"><span>答对</span><span>答错或漏选</span></div>
  </section>;
}
