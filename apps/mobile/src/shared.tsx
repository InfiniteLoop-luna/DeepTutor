import { memo, type ReactNode } from "react";
import { ChevronLeft, Check, X, CircleMinus } from "lucide-react";
import katex from "katex";
import { answerText, missingAnswer, type Question } from "./questions";
import type { Attempt } from "./study";
import { SavedPhoto } from "./Photo";

export const resultName = { correct: "回答正确", partial: "部分正确", incorrect: "回答错误" };

export function TopBar({ title, back, children }: {
  title: string;
  back: () => void;
  children?: ReactNode;
}) {
  return <header className="topbar">
    <button className="square back" onClick={back} aria-label="返回"><ChevronLeft /></button>
    <h1>{title}</h1>
    <div>{children}</div>
  </header>;
}

// Text outside math stays a React text node. Never insert raw question HTML.
export const Content = memo(function Content({ text }: { text: string }) {
  const parts = text.split(/(\$\$[\s\S]+?\$\$|\$[^$\n]+\$|\\\([\s\S]+?\\\)|\\\[[\s\S]+?\\\])/g);
  return <span className="content">{parts.map((part, i) => {
    if (i % 2 === 0) return part;
    const displayMode = part.startsWith("$$") || part.startsWith("\\[");
    const n = part[0] === "$" && !displayMode ? 1 : 2;
    try {
      const html = katex.renderToString(part.slice(n, -n), {
        displayMode, trust: false, maxExpand: 300, maxSize: 10, strict: "ignore",
      });
      return <span key={i} dangerouslySetInnerHTML={{ __html: html }} />;
    } catch {
      return part;
    }
  })}</span>;
});

export function Choices({ q, selected, reveal, choose }: {
  q: Question;
  selected: string[];
  reveal: boolean;
  choose?: (key: string) => void;
}) {
  return <div className="choices">
    {Object.entries(q.options).map(([key, text]) => {
      const active = selected.includes(key);
      const correct = q.correct_answer.includes(key);
      const state = reveal && correct ? "correct" : active ? (reveal ? "incorrect" : "selected") : "";
      const Icon = reveal && !correct ? X : Check;
      return <button key={key} className={"choice " + state} aria-pressed={active}
        aria-label={q.question_type === "true_false" ? text : key + " " + text}
        disabled={reveal || !choose} onClick={() => choose?.(key)}>
        {q.question_type !== "true_false" && <span className="letter">{key}</span>}
        <Content text={text} />
        {(active || (reveal && correct)) && <Icon size={19} aria-hidden="true" />}
      </button>;
    })}
  </div>;
}

export function Solution({ q, attempt }: { q: Question; attempt?: Attempt }) {
  const result = attempt?.result;
  const short = q.question_type === "short_answer";
  const Icon = result === "partial" ? CircleMinus : result === "incorrect" ? X : Check;
  return <section className={"solution panel " + (result ?? "correct")} role="status">
    {result && <strong className="verdict"><Icon size={19}/>{short ? "自评 · " : ""}{resultName[result]}</strong>}
    {short ? <div className="reference"><h3>{q.correct_answer[0] === missingAnswer ? "自评提示" : "参考答案"}</h3>
      <Content text={q.correct_answer[0] ?? ""}/></div> :
    <div className="answers">
      <span>正确答案 <b>{answerText(q, q.correct_answer)}</b></span>
      {attempt && <span>我的答案 <b>{answerText(q, attempt.selected)}</b></span>}
    </div>}
    {q.solutionPhoto && <SavedPhoto hash={q.solutionPhoto} label="答案图"/>}
    {q.explanation && <div className="explanation"><h3>解析</h3><Content text={q.explanation} /></div>}
  </section>;
}
