import { useState } from "react";
import { Check, FileJson, Plus, Trash2 } from "lucide-react";
import {
  booleanOptions, fingerprint, importLimit, keys, prepareImport, readQuestion, toggleChoice, typeNames,
  type Question, type QuestionType,
} from "./questions";
import { Content, TopBar } from "./shared";
import { PhotoPicker } from "./Photo";
import { TextbookPicker } from "./TextbookPicker";
import type { Photo } from "./photos";

interface Props {
  existing: Question[];
  save: (items: Question[], photos?: Photo[]) => void;
  back: () => void;
}

export function Add({ existing, save, back }: Props) {
  const [mode, setMode] = useState<"manual" | "file">("manual");
  const [type, setType] = useState<QuestionType>("single_choice");
  const [options, setOptions] = useState(["", "", "", ""]);
  const [selected, setSelected] = useState<string[]>([]);
  const [section, setSection] = useState("");
  const [error, setError] = useState("");
  const [preview, setPreview] = useState<ReturnType<typeof prepareImport> | null>(null);
  const [reading, setReading] = useState(false);
  const [photo, setPhoto] = useState<Photo>();
  const [solution, setSolution] = useState<Photo>();
  const [processing, setProcessing] = useState(false);
  const [typeChosen, setTypeChosen] = useState(false);
  const bool = type === "true_false";
  const short = type === "short_answer";

  async function loadFile(file: File) {
    setReading(true);
    setPreview(null);
    setError("");
    try {
      if (file.size > importLimit) throw new Error("文件过大，请选择 5 MB 以内的 JSON 文件");
      const rows: unknown = JSON.parse((await file.text()).replace(/^\uFEFF/, ""));
      setPreview(prepareImport(rows, existing));
    } catch (e) {
      setError(e instanceof SyntaxError ? "无法读取 JSON，请检查文件内容和编码" : (e as Error).message);
    } finally {
      setReading(false);
    }
  }

  return <>
    <TopBar title="添加题目" back={back} />
    <div className="segmented">
      <button aria-pressed={mode === "manual"} onClick={() => { setError(""); setMode("manual"); }}>本机录入</button>
      <button aria-pressed={mode === "file"} onClick={() => { setError(""); setMode("file"); }}>导入文件</button>
    </div>
    <form hidden={mode !== "manual"} onSubmit={event => {
      event.preventDefault();
      if (processing) return;
      const input = Object.fromEntries(new FormData(event.currentTarget));
      try {
        const q = readQuestion({
          ...input, question_type: type, options: short ? {} : options, textbook_section_id: section,
          correct_answer: short ? input.reference : bool ? selected[0] : selected,
        }, undefined, {
          ...(photo && { photo: photo.hash }), ...(solution && { solutionPhoto: solution.hash }),
        });
        const key = fingerprint(q);
        if (existing.some(item => fingerprint(item) === key)) throw new Error("这道题已在你的题库中");
        const files = new Map<string, Photo>();
        for (const file of [photo, solution]) if (file) files.set(file.hash, file);
        setError("");
        save([q], [...files.values()]);
      } catch (e) {
        setError((e as Error).message);
      }
    }}>
      <PhotoPicker value={photo} processing={processing} onProcessing={setProcessing} onChange={image => {
        setPhoto(image);
        if (image && !typeChosen && !options.some(Boolean) && !selected.length) setType("short_answer");
      }} />
      <label>题型<select value={type} disabled={processing} onChange={event => {
        setTypeChosen(true);
        setType(event.target.value as QuestionType);
        setSelected([]);
        setError("");
      }}>
        {Object.entries(typeNames).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
      <label>{photo ? "题干或标题（选填）" : "题干"}<textarea name="question" rows={photo ? 2 : 3} required={!photo}
        placeholder={photo ? "简写题目，方便日后搜索" : "输入题目，可用 $...$ 输入公式"} /></label>
      <label hidden={!short}>参考答案<textarea name="reference" rows={2} disabled={!short} required={short && !solution}
        placeholder="输入参考答案，或在下方添加答案图" /></label>
      {short ? <p className="muted">练习时先在纸上作答，再查看参考答案并自评。</p> : <>
      <div className="section-title"><b>正确答案</b><small>{bool ? "选择判断结果" : "点选左侧字母标记答案"}</small></div>
      <div className="option-inputs">
        {(bool ? Object.keys(booleanOptions) : options.map((_, i) => keys[i])).map((key, index) =>
          <div className="option-edit" key={key}>
            <button type="button" aria-label={bool ? booleanOptions[key as keyof typeof booleanOptions] : "正确答案 " + key}
              aria-pressed={selected.includes(key)} onClick={() => setSelected(toggleChoice(type, selected, key))}>
              {bool ? booleanOptions[key as keyof typeof booleanOptions] : key}
              {selected.includes(key) && bool && <Check size={16}/>}
            </button>
            {!bool && <input aria-label={"选项 " + key} placeholder={"选项 " + key} value={options[index]}
              onChange={e => setOptions(options.map((v, i) => i === index ? e.target.value : v))} />}
          </div>
        )}
      </div>
      {!bool && <div className="row option-tools">
        {options.length < keys.length && <button type="button" className="link" onClick={() => setOptions([...options, ""])}>
          <Plus size={16}/>添加选项
        </button>}
        {options.length > 2 && <button type="button" className="link" onClick={() => {
          setSelected(selected.filter(k => k !== keys[options.length - 1]));
          setOptions(options.slice(0, -1));
        }}><Trash2 size={15}/>移除末项</button>}
      </div>}
      </>}
      <PhotoPicker solution value={solution} processing={processing} onProcessing={setProcessing} onChange={setSolution} />
      <div className="book-field">
        <b>课本章节</b> <small>选填</small>
        <TextbookPicker value={section} change={setSection}/>
      </div>
      <label>标签<input name="tags" placeholder={section ? "其他标签，用逗号分隔" : "如 数学，函数（首个标签用于分组）"} /></label>
      <label>解析<textarea name="explanation" rows={2} placeholder="填写解题思路，选填" /></label>
      {error && <p className="error" role="alert">{error}</p>}
      <button type="submit" disabled={processing} className="primary full">保存到本机</button>
    </form>
    {mode === "file" && <section className="import">
      <label className="file-picker">
        <FileJson size={34}/>
        <strong>{reading ? "正在检查文件…" : "选择 JSON 题库"}</strong>
        <small>单次最多 500 题，文件不超过 5 MB</small>
        <input type="file" aria-label="选择 JSON 题库" accept=".json,application/json" disabled={reading}
          onChange={e => {
            const file = e.target.files?.[0];
            e.target.value = "";
            if (file) void loadFile(file);
          }} />
      </label>
      <p>支持单选、多选、判断和简答题。文件只在本机读取。恢复学习备份请到“记录 → 备份与恢复”。</p>
      {error && <p className="error" role="alert">{error}</p>}
      {preview && <div className="panel preview">
        <h2>新增 {preview.added.length} 题</h2>
        <p>跳过 {preview.duplicates} 道重复题，不导入历史作答。</p>
        {preview.added.slice(0, 3).map(q => <div key={q.id}><Content text={q.question}/></div>)}
        {preview.added.length > 0 && <button className="primary full" onClick={() => save(preview.added)}>确认导入</button>}
      </div>}
    </section>}
  </>;
}
