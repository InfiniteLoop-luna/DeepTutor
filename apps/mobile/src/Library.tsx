import { useMemo, useState, type ReactNode } from "react";
import { BookOpen, CheckCheck, ChevronRight, FilePlus2, Image, Play, RefreshCw, Search, ShieldCheck, X } from "lucide-react";
import { Capacitor } from "@capacitor/core";
import { displayTags, fallbackGroup, typeLabel, type Question } from "./questions";
import { type Attempt, type StudyData } from "./study";
import { Content, resultName } from "./shared";
import { isLocationTag, textbookFor, textbookGroups, textbookLabel, textbookPath, textbookSubject } from "./curriculum";
import { TextbookPicker } from "./TextbookPicker";

type Detail = (question: Question, attempt?: Attempt) => void;
export const initialFilters = { filter: "", tag: "", section: "", alternate: false, view: "" };

function filterTags(q: Question, notes: StudyData["notes"]) {
  const note = notes?.[q.id];
  const labels = [...displayTags(q).filter(t => !t.startsWith("题型 · ")), "题型 · " + typeLabel(q)];
  if (note?.solution) labels.push("解析 · 已存 AI 解析");
  if (note?.diagnosis) labels.push("解析 · 已有 AI 批改");
  if (note?.hint) labels.push("解析 · 已存提示");
  if (note?.method) labels.push("解析 · 已存解题方法");
  if (!q.explanation && !q.solutionPhoto && !note?.solution) labels.push("解析 · 待补解析");
  return labels;
}

function bankFilters(list: Question[], notes: StudyData["notes"]) {
  const counts = new Map<string, number>();
  for (const q of list) {
    for (const tag of filterTags(q, notes)) {
      if (!isLocationTag(tag)) counts.set(tag, (counts.get(tag) ?? 0) + 1);
    }
  }
  const groups: Record<string, string[]> = { 科目: [], 解析: [], 套题: [], 来源: [], 题型与答案: [], 标签: [] };
  const collator = new Intl.Collator("zh-CN", { numeric: true });
  for (const tag of [...counts.keys()].sort(collator.compare)) {
    if (["数学", "物理", "化学"].includes(tag)) groups.科目.push(tag);
    else if (tag.startsWith("解析 · ")) groups.解析.push(tag);
    else if (tag.startsWith("套题 · ")) groups.套题.push(tag);
    else if (tag.startsWith("来源 · ")) groups.来源.push(tag);
    else if (tag.startsWith("题型 · ") || tag === "待补答案") groups.题型与答案.push(tag);
    else groups.标签.push(tag);
  }
  return { counts, groups: Object.entries(groups).filter(([, tags]) => tags.length) };
}

export function QuestionRow({ q, attempt, open, history = false, dueLabel }: {
  q: Question; attempt?: Attempt; open: Detail; history?: boolean; dueLabel?: string;
}) {
  const node = textbookFor(q);
  const location = node ? textbookSubject(node) + " · " + node.title : fallbackGroup(q);
  return <button className="panel question-row" onClick={() => open(q, attempt)}>
    <div className="row-meta">
      <span className="tag">{typeLabel(q)}</span>
      {q.photo && <Image size={15} aria-label="含题图"/>}
      {dueLabel ? <b className="due-label">{dueLabel}</b> : history && attempt ? new Date(attempt.at).toLocaleString("zh-CN", {
        month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
      }) : <span className="truncate">{location}{q.id.startsWith("sample-") && " · 示例"}</span>}
      {attempt && <span className={"status " + attempt.result}>{resultName[attempt.result]}</span>}
    </div>
    <div className="row"><Content text={q.question} /><ChevronRight size={18} /></div>
  </button>;
}

export function Library({ items, latest, mistakes, pending, practice, add, open, home, backup, notes, filters, change,
  sync, archived, removed }: {
  sync: () => void; archived: Question[]; removed: Set<string>;
  filters: typeof initialFilters; change: (value: typeof initialFilters) => void;
  items: Question[];
  notes?: StudyData["notes"];
  latest: Map<string, Attempt>;
  mistakes: boolean;
  pending: Question[];
  practice: (title: string, questions: Question[]) => void;
  add: () => void; open: Detail; home: () => void; backup: () => void;
}) {
  const { filter, tag, section, alternate, view } = filters;
  const [limit, setLimit] = useState(30);
  function update(next: Partial<typeof initialFilters>) {
    change({ ...filters, ...next });
    setLimit(30);
  }
  const list = useMemo(() => {
    if (mistakes) return alternate ? items : pending;
    if (view === "history") return archived;
    if (view === "removed") return items.filter(q => removed.has(q.id));
    return alternate ? items.filter(q => !q.id.startsWith("sample-")) : items;
  }, [alternate, mistakes, items, pending, archived, removed, view]);
  const keyword = filter.trim().toLowerCase();
  // Each picker counts matches under the other filters, excluding its own selection.
  const { counts, groups, books } = useMemo(() => {
    const matches = keyword ? list.filter(q => {
      const node = textbookFor(q);
      return [q.question, q.explanation, node && textbookPath(node), ...Object.values(notes?.[q.id] ?? {}),
        ...q.tags, ...filterTags(q, notes), ...Object.values(q.options)].join(" ").toLowerCase().includes(keyword);
    }) : list;
    const byBook = textbookGroups(matches);
    const books = tag ? textbookGroups(matches.filter(q => filterTags(q, notes).includes(tag))) : byBook;
    return { ...bankFilters(byBook.get(section) ?? [], notes), books };
  }, [list, keyword, notes, section, tag]);
  const shown = books.get(section) ?? [];
  const title = textbookLabel(section);
  const narrowed = keyword || section || tag;
  const labels = mistakes ? ["待重练", "全部错题"] : ["全部", "我的题目"];
  return <>
    <div className="heading">
      <h1>{mistakes ? "错题本" : "题库"}</h1>
      {!mistakes && <div className="row">
        <button className="link" onClick={sync}><RefreshCw size={17}/>同步</button>
        <button className="link" onClick={add}><FilePlus2 size={18} />添加题目</button>
      </div>}
    </div>
    {!mistakes && (archived.length > 0 || removed.size > 0) &&
      <select className="bank-filter" aria-label="按同步状态筛选" value={view}
        onChange={e => update({ ...initialFilters, view: e.target.value })}>
        <option value="">当前题库</option>
        {removed.size > 0 && <option value="removed">仅本机 · 来源已移除（{removed.size}）</option>}
        {archived.length > 0 && <option value="history">历史版本（{archived.length}）</option>}
      </select>}
    <div className="search">
      <Search size={19}/>
      <input type="search" aria-label="搜索题库" value={filter} placeholder="搜索题目、章节或解析" onChange={e => update({ filter: e.target.value })} />
      {filter && <button aria-label="清空" onClick={() => update({ filter: "" })}><X size={18}/></button>}
    </div>
    <div className="bank-tools">
      <TextbookPicker value={section} change={section => update({ section })} groups={books}/>
      {(groups.length > 0 || tag) && <select className="bank-filter" aria-label="按题库或标签筛选" value={tag}
        onChange={e => update({ tag: e.target.value })}>
        <option value="">全部标签</option>
        {tag && !counts.has(tag) && <option value={tag}>{tag}（0）</option>}
        {groups.map(([name, tags]) => <optgroup key={name} label={name}>
          {tags.map(t => <option key={t} value={t}>{t}（{counts.get(t)}）</option>)}
        </optgroup>)}
      </select>}
    </div>
    {title && <div className="book-selection">
      <span className="grow">{title}</span>
      <button className="square" aria-label="清除章节筛选" onClick={() => update({ section: "" })}><X size={18}/></button>
    </div>}
    <div className="filters">
      {labels.map((label, i) => <button key={label} aria-pressed={alternate === !!i}
        onClick={() => update({ alternate: !!i, tag: "" })}>{label}</button>)}
      {!mistakes && <button className="link" onClick={backup}>导入离线题库</button>}
    </div>
    {shown.length ? <>
      <div className="section-title"><span>共 {shown.length} 题</span>
        <button className="link" onClick={() => practice(title || tag || (mistakes ? "错题重练" : "题库练习"), shown)}>
          <Play size={15} fill="currentColor"/>{mistakes ? "开始重练" : "练习这些题"}
        </button>
      </div>
      <section className="stack">
        {shown.slice(0, limit).map(q => <QuestionRow key={q.id} q={q} attempt={latest.get(q.id)} open={open}/>)}
        {limit < shown.length && <button className="secondary" onClick={() => setLimit(limit + 30)}>加载更多</button>}
      </section>
    </> : <div className="empty">
      {mistakes ? <CheckCheck /> : <BookOpen />}
      <h2>{narrowed ? "没有匹配的题目" : mistakes ? (alternate ? "还没有错题" : "暂无待重练的题目") : "添加第一道题"}</h2>
      <p>{narrowed ? "试试其他章节、标签或关键词。" : mistakes ? "答错或漏选的题目会在这里出现。" : "支持拍照、手动录题和导入 JSON 题库。"}</p>
      <button className="primary" onClick={narrowed ? () => update({ filter: "", section: "", tag: "" }) : mistakes ? home : add}>
        {narrowed ? "清除筛选" : mistakes ? "去练习" : "添加题目"}
      </button>
    </div>}
  </>;
}

export function History({ data, byId, toggle, open, backup, users, children }: {
  users: ReactNode;
  data: StudyData; byId: Map<string, Question>; toggle: () => void; open: Detail; backup: () => void; children: ReactNode;
}) {
  const [limit, setLimit] = useState(30);
  const total = data.attempts.length;
  const right = data.attempts.filter(a => a.result === "correct").length;
  return <>
    <div className="heading"><h1>学习记录</h1>{users}</div>
    <div className="panel stats">
      <div><b>{total}</b>累计作答</div>
      <div><b>{right}</b>答对次数</div>
      <div><b>{total ? Math.round(right / total * 100) + "%" : "—"}</b>正确率</div>
    </div>
    {children}
    <section className="panel preferences">
      <label className="row">显示示例题<input type="checkbox" role="switch" checked={data.showExamples} onChange={toggle}/></label>
      <p>已录入 {data.questions.length} 题。隐藏示例题后，历史作答和当前练习仍会保留。</p>
      <p>{Capacitor.isNativePlatform()
        ? "题目和进度保存在这台设备上。删除 App 可能丢失记录。"
        : "这是浏览器预览。数据只保存在当前浏览器，清除网站数据会丢失记录。"}</p>
    </section>
    <button className="panel row backup-entry full" onClick={backup}>
      <span className="icon blue"><ShieldCheck /></span>
      <span className="grow"><b>备份与恢复</b><small>导出题库、照片和学习记录</small></span>
      <ChevronRight size={18}/>
    </button>
    <div className="section-title"><h2>最近作答</h2></div>
    <section className="stack">
      {!total && <p className="muted">完成第一道题后，可以在这里回看答案和解析。</p>}
      {data.attempts.slice(-limit).reverse().map(a => {
        const q = byId.get(a.questionId);
        return q && <QuestionRow key={a.id} q={q} attempt={a} open={open} history/>;
      })}
      {limit < total && <button className="secondary" onClick={() => setLimit(limit + 30)}>加载更多</button>}
    </section>
  </>;
}
