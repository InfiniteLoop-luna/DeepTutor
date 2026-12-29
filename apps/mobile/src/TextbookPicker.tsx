import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { BookOpen, Check, ChevronDown, ChevronRight, X } from "lucide-react";
import { subjects, textbookLabel, textbookNodes, unfiled, type TextbookNode } from "./curriculum";
import type { Question } from "./questions";
import "./textbooks.css";

interface PickerProps {
  value: string;
  change: (id: string) => void;
  // Without counts, a new question can be filed in any chapter or section.
  groups?: Map<string, Question[]>;
}

export function TextbookPicker({ value, change, groups }: PickerProps) {
  const [open, setOpen] = useState(false);
  const title = textbookLabel(value);
  const label = groups ? "课本目录" : "选择课本章节";

  return <div className="book-picker">
    <button type="button" className="book-trigger" aria-haspopup="dialog"
      aria-expanded={open} onClick={() => setOpen(true)}>
      <BookOpen size={18}/><span>{groups || !title ? label : title}</span><ChevronDown size={16}/>
    </button>
    {title && !groups && <button type="button" className="square" aria-label="取消章节归属"
      onClick={() => change("")}><X size={17}/></button>}
    {open && createPortal(<TextbookSheet value={value} groups={groups} change={id => {
      change(id);
      setOpen(false);
    }} close={() => setOpen(false)} />, document.body)}
  </div>;
}

function TextbookSheet({ value, groups, change, close }: PickerProps & { close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [expanded, setExpanded] = useState(() => {
    const path = textbookNodes.get(value)?.path;
    const first = subjects.find(s => groups?.has(s.id)) ?? subjects[0];
    return new Set(path ?? [first.id]);
  });

  useEffect(() => {
    const sheet = dialog.current!;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    if (sheet.showModal) sheet.showModal();
    else sheet.setAttribute("open", ""); // Early iOS 15 WebViews
    if (value) sheet.querySelector('[aria-pressed="true"]')?.scrollIntoView({ block: "center" });
    return () => {
      sheet.close?.();
      document.body.style.overflow = overflow;
    };
  }, [value]);

  function branch(node: TextbookNode) {
    const { id, path, children, title } = node;
    const canExpand = children.length > 0;
    const isOpen = canExpand && expanded.has(id);
    const canChoose = groups ? groups.has(id) : path.length >= 3;
    const toggle = () => {
      const next = new Set(expanded);
      if (isOpen) next.delete(id);
      else next.add(id);
      setExpanded(next);
    };
    return <li key={id}>
      <div className={"book-node level-" + path.length + (value === id ? " chosen" : "")}>
        {canExpand ? <button type="button" className="square" aria-expanded={isOpen}
          aria-label={(isOpen ? "收起" : "展开") + title} onClick={toggle}>
          {isOpen ? <ChevronDown size={18}/> : <ChevronRight size={18}/>}
        </button> : <span className="book-dot"/>}
        <button type="button" className="book-choice" disabled={!canChoose && !canExpand}
          aria-pressed={canChoose ? value === id : undefined}
          aria-expanded={!canChoose && canExpand ? isOpen : undefined}
          onClick={() => canChoose ? change(id) : toggle()}>
          <span className="grow">{title}{node.edition && <small>{node.edition}</small>}</span>
          {value === id && <Check size={16}/>}
          {groups && <span className="book-count">{groups.get(id)?.length ?? 0} 题</span>}
        </button>
      </div>
      {isOpen && <ul>{children.map(branch)}</ul>}
    </li>;
  }

  return <dialog ref={dialog} className="book-overlay" aria-label="课本目录" onCancel={close}
    onClick={e => { if (e.target === e.currentTarget) close(); }}
    onKeyDown={e => { if (e.key === "Escape") close(); }}>
    <div className="book-sheet">
      <header>
        <div className="row"><BookOpen size={21}/><h2 className="grow">课本目录</h2>
          <button type="button" aria-label="关闭课本目录" className="square" onClick={close}><X size={20}/></button>
        </div>
        <small>{groups ? "点左侧箭头展开，点名称选择本级及下属题目。" : "展开课本，选择题目所属的章或小节。"}</small>
      </header>
      <div className="book-scroll">
        {groups && <div className="book-scope">
          <button type="button" aria-pressed={!value} onClick={() => change("")}>全部题目 · {groups.get("")?.length}</button>
          {(groups.has(unfiled) || value === unfiled) && <button type="button" aria-pressed={value === unfiled}
            onClick={() => change(unfiled)}>未归入教材 · {groups.get(unfiled)?.length ?? 0}</button>}
        </div>}
        <ul>{subjects.map(branch)}</ul>
      </div>
    </div>
  </dialog>;
}
