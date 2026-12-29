import { useEffect, useRef, useState } from "react";
import { CheckCircle2, Eye, Trophy } from "lucide-react";
import { displayLabel, displayTags, imageImport, missingAnswer, typeLabel, type Question } from "./questions";
import type { Attempt, Round } from "./study";
import { Choices, Content, Solution, TopBar } from "./shared";
import { SavedPhoto } from "./Photo";
import { StudyAI, type HelpProps } from "./StudyAI";
import { isLocationTag, textbookFor, textbookPath, textbookSubject } from "./curriculum";

function QuestionTitle({ q }: { q: Question }) {
  const node = textbookFor(q);
  const subject = node && textbookSubject(node);
  const tags = displayTags(q).filter(t => t !== imageImport && !t.startsWith("题型 · ") &&
    !(node && (isLocationTag(t) || t === subject)));
  return <>
    {node && <p className="question-book">{textbookPath(node)}</p>}
    <div className="row-meta">
      <span className="tag">{typeLabel(q)}</span>
      {!!tags.length && <span>{tags.join(" · ")}</span>}
      {q.id.startsWith("sample-") && <span>示例</span>}
    </div>
    <h2 className="prompt"><Content text={q.question} /></h2>
    {q.photo && <SavedPhoto hash={q.photo} label="题图" />}
  </>;
}

export function Practice({ round, q, user, attempt, back, select, advance, assess, busy, due, note, computer, saveNote }: HelpProps & {
  user: string;
  round: Round; q: Question; attempt?: Attempt; back: () => void;
  due?: number;
  select: (key: string) => void; advance: () => void; busy: boolean;
  assess: (correct: boolean) => void;
}) {
  const feedback = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (attempt || round.revealed) feedback.current?.scrollIntoView({ block: "nearest" });
  }, [attempt, round.revealed]);
  const last = round.index + 1 === round.ids.length;
  const short = q.question_type === "short_answer";
  const selfOnly = short && q.correct_answer[0] === missingAnswer;

  return <>
    <TopBar title={displayLabel(round.title)} back={back}>
      <span className="position">{round.index + 1} / {round.ids.length}</span>
    </TopBar>
    <div className="track practice-track">
      <span style={{ width: ((round.index + 1) / round.ids.length) * 100 + "%" }}/>
    </div>
    <p className="muted practice-user">练习用户 · {user}</p>
    <QuestionTitle q={q} />
    <Choices q={q} selected={round.selected} reveal={!!attempt} choose={busy ? undefined : select} />
    {short && !round.revealed && <p className="muted">{selfOnly
      ? "原题暂无参考答案，请完成后自行核对。" : "先在纸上作答，再对照参考答案给自己评分。"}</p>}
    {(attempt || round.revealed) && <div className="feedback" ref={feedback}>
      <Solution q={q} attempt={attempt}/>
      {attempt && due && <p className="next-review">{due <= Date.now() ? "已到复习时间" : "下次复习"} · {new Date(due).toLocaleString("zh-CN", {
        month: "long", day: "numeric", hour: "2-digit", minute: "2-digit",
      })}</p>}
    </div>}
    <StudyAI key={q.id + (attempt || round.revealed ? "-after" : "-before")} q={q}
      stage={attempt || round.revealed ? "revealed" : "practice"} note={note} computer={computer} saveNote={saveNote}/>
    <footer className="action">
      {round.revealed && !attempt ? <div className="row full">
        <button className="secondary grow" disabled={busy} onClick={() => assess(false)}>需要重练</button>
        <button className="primary grow" disabled={busy} onClick={() => assess(true)}>答对了</button>
      </div> : <button className="primary full" disabled={busy || (!short && !round.selected.length)} onClick={advance}>
        {attempt ? (last ? "完成练习" : "下一题") : selfOnly ? "完成作答，进行自评" : short ? "查看参考答案" : "提交答案"}
      </button>}
    </footer>
  </>;
}

export function Detail({ q, attempt, back, practice, note, computer, saveNote }: HelpProps & {
  q: Question; attempt?: Attempt; back: () => void; practice: () => void;
}) {
  const [show, setShow] = useState(!!attempt);
  return <>
    <TopBar title="题目详情" back={back} />
    <QuestionTitle q={q} />
    <Choices q={q} selected={attempt?.selected ?? []} reveal={show} />
    {show ? <Solution q={q} attempt={attempt} /> :
      <button className="secondary full" onClick={() => setShow(true)}><Eye size={18}/>
        {q.correct_answer[0] === missingAnswer ? "查看自评提示与解析" : "查看答案与解析"}</button>}
    <StudyAI key={q.id} q={q} stage={show ? "revealed" : "detail"} note={note} computer={computer} saveNote={saveNote}/>
    <footer className="action">
      <button className="primary full" onClick={practice}>{attempt ? "再练一次" : "练这道题"}</button>
    </footer>
  </>;
}

export function Summary({ attempts, retry, home }: {
  attempts: Attempt[]; retry: (wrong: Attempt[]) => void; home: () => void;
}) {
  const wrong = attempts.filter(a => a.result !== "correct");
  return <section className="summary">
    <span className="medal"><Trophy size={44}/></span>
    <h1>本轮练习完成</h1>
    <div className="count"><strong>{attempts.length - wrong.length}</strong> / {attempts.length} 题答对</div>
    <p>{wrong.length ? wrong.length + " 道题已加入待重练列表。" : "这一轮全部答对了！"}</p>
    <p className="saved"><CheckCircle2 size={15}/>作答已保存到本机</p>
    {!!wrong.length && <button className="primary full" onClick={() => retry(wrong)}>重练本轮错题</button>}
    <button className={(wrong.length ? "secondary" : "primary") + " full"} onClick={home}>回到学习首页</button>
  </section>;
}
