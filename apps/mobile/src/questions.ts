import { locationTags } from "./curriculum";

export const typeNames = {
  single_choice: "单选题",
  multi_choice: "多选题",
  true_false: "判断题",
  short_answer: "简答题",
};
export type QuestionType = keyof typeof typeNames;
export interface Question {
  id: string;
  question: string;
  question_type: QuestionType;
  options: Record<string, string>;
  correct_answer: string[];
  explanation: string;
  tags: string[];
  textbook_section_id?: string;
  photo?: string;
  solutionPhoto?: string;
}

export const keys = "ABCDEFGHIJ";
export const booleanOptions = { true: "正确", false: "错误" };
export const importLimit = 5 * 1024 * 1024;
export const importCount = 500;
export const missingAnswer = "原题未提供参考答案，请自行核对后评分。";

export function typeLabel(q: Question) {
  const source = q.tags.find(t => t.startsWith("题型 · "));
  return q.question_type === "short_answer" && source ? source.slice(5) : typeNames[q.question_type];
}

// Keep source filenames in the bank for search, backup and sync. Older practice
// rounds may also have saved a source filter as their title.
const generatedPhoto = /^来源\s*[·.．:：]\s*(?:image|img|dsc[nf]?|pxl|screenshot|微信图片|图片|截图)?[-_ (]*\d[\d_ ().-]*\.(?:jpe?g|png|webp|heic|heif|gif|bmp|tiff?|avif)$/i;
export const imageImport = "来源 · 图片导入";

export function displayLabel(label: string) {
  return generatedPhoto.test(label) ? imageImport : label;
}

export function displayTags(q: Pick<Question, "tags">) {
  return [...new Set(q.tags.map(displayLabel))];
}

export function fallbackGroup(q: Pick<Question, "tags">) {
  return q.tags.find(t => !/^(来源|套题|题型|解析)\s*[·.．:：]/.test(t) && t !== "待补答案") ?? "未分类";
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function plain(value: unknown, field: string) {
  if (typeof value === "number") value = String(value);
  if (typeof value !== "string" || !value.trim()) throw new Error("请填写" + field);
  if (value.length > 20_000) throw new Error(field + "不能超过 20000 个字符");
  if (/!\[|<\s*(?:img|svg|video|audio|iframe)\b|\/api\/|\\(?:includegraphics|html|href|url)/i.test(value)) {
    throw new Error(field + "中含有图片或外部资源，暂不支持离线导入");
  }
  return value.trim();
}

function readType(raw: unknown): QuestionType {
  if (typeof raw === "string") raw = raw.trim().toLowerCase();
  if (raw === "multiple_choice" || raw === "mcq") return "single_choice";
  if (raw === "multiple_select") return "multi_choice";
  if (raw === "essay" || raw === "free_response") return "short_answer";
  for (const [key, label] of Object.entries(typeNames)) {
    if (raw === key || raw === label || raw === label.slice(0, -1)) return key as QuestionType;
  }
  throw new Error("请使用单选、多选、判断或简答题");
}

function readOptions(row: Record<string, unknown>, type: QuestionType) {
  if (type === "true_false") return booleanOptions;
  const raw = row.options ?? row.选项 ?? Object.fromEntries([...keys].map(k =>
    [k, row[k] ?? row[k.toLowerCase()] ?? row["选项" + k]]
  ));
  if (!Array.isArray(raw) && !isRecord(raw)) throw new Error("选项格式错误");
  if (Object.keys(raw).length > keys.length) throw new Error("最多支持十个选项");
  const options: Record<string, string> = {};
  for (const [index, text] of Object.entries(raw)) {
    if (text == null || text === "") continue;
    const key = Array.isArray(raw) ? keys[Number(index)] : index.trim().toUpperCase();
    if (!key || !/^[A-J]$/.test(key) || Object.keys(options).includes(key)) {
      throw new Error("选项编号应为 A 至 J，且不能重复");
    }
    options[key] = plain(text, "选项 " + key);
  }
  if (type === "short_answer") {
    if (Object.keys(options).length) throw new Error("简答题不能包含选项");
    return options;
  }
  if (Object.keys(options).length < 2) throw new Error("至少需要两个选项");
  return Object.fromEntries(Object.entries(options).sort(([a], [b]) => a.localeCompare(b)));
}

function readAnswer(raw: unknown, type: QuestionType, options: Record<string, string>) {
  if (type === "true_false") {
    if (typeof raw !== "boolean" && typeof raw !== "string" && typeof raw !== "number") {
      throw new Error("判断题答案应为对或错");
    }
    const value = String(raw).trim().toLowerCase();
    if (["true", "t", "正确", "对", "是", "1", "√", "✓"].includes(value)) return ["true"];
    if (["false", "f", "错误", "错", "否", "0", "×", "✗"].includes(value)) return ["false"];
    throw new Error("判断题答案应为对或错");
  }
  if (typeof raw === "string" && type === "multi_choice" && /^[A-J]{2,10}$/i.test(raw.trim())) {
    raw = [...raw.trim()];
  }
  const parts = typeof raw === "string" ? raw.trim().split(/[,，、;；\s]+/) : raw;
  if (!Array.isArray(parts)) throw new Error("请选择正确答案");
  const answer = [...new Set(parts.map(k => plain(k, "正确答案").toUpperCase()))].sort();
  if (answer.some(k => !Object.keys(options).includes(k))) throw new Error("答案与选项不匹配");
  if (type === "single_choice" && answer.length !== 1) throw new Error("单选题需要一个正确答案");
  if (type === "multi_choice" && answer.length < 2) throw new Error("多选题至少需要两个正确答案");
  return answer;
}

// Works in WKWebView and in LAN previews without a secure-context UUID API.
export function localId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, "0")).join("");
}

// Keep the original tags when an older question is already at the tag limit.
// The structured ID alone is sufficient for the catalog.
export function tagsWithSection(tags: string[], section: string) {
  const labels = [...new Set([...locationTags(section), ...tags])];
  return labels.length <= 20 ? labels : [...new Set(tags)];
}

export function readQuestion(row: unknown, id = localId(), media: Pick<Question, "photo" | "solutionPhoto"> = {}): Question {
  if (!isRecord(row)) throw new Error("题目格式错误");
  const type = readType(row.question_type ?? row.type ?? row.题型);
  if ([row.parts, row.小问, row.images, row.attachments, row.media, row.image_url, row.photo, row.solutionPhoto]
    .some(field => Array.isArray(field) ? field.length > 0 : Boolean(field))) {
    throw new Error("暂不支持多小问或带附件的题目");
  }
  const options = readOptions(row, type);
  const rawTags = row.tags ?? row.标签 ?? row.分类 ?? [];
  const tags = typeof rawTags === "string" ? rawTags.split(/[,，;；、]/) : rawTags;
  if (!Array.isArray(tags)) throw new Error("标签应为文字或数组");
  const section = row.textbook_section_id ? plain(row.textbook_section_id, "课本章节") : "";
  const labels = tagsWithSection(tags.filter(Boolean).map(t => plain(t, "标签")), section);
  if (section.length > 100 || labels.length > 20 || labels.some(t => t.length > 100)) {
    throw new Error("最多 20 个标签，每个标签和章节编号不超过 100 字");
  }
  const explanation = row.explanation ?? row.解析;
  const answer = row.correct_answer ?? row.answer ?? row.答案 ?? row.正确答案;
  const prompt = row.question ?? row.题目 ?? row.题干;
  return {
    id, question_type: type, ...media,
    question: media.photo && !String(prompt ?? "").trim() ? "请根据图片作答" : plain(prompt, "题干"),
    options,
    correct_answer: type === "short_answer"
      ? (media.solutionPhoto && !String(answer ?? "").trim() ? [] : [plain(answer, "参考答案")])
      : readAnswer(answer, type, options),
    explanation: explanation ? plain(explanation, "解析") : "",
    tags: labels, ...(section && { textbook_section_id: section }),
  };
}

export function fingerprint(q: Question) {
  return JSON.stringify([q.question_type, q.question, q.options, q.correct_answer, q.photo, q.solutionPhoto]);
}

export function prepareImport(input: unknown, existing: Question[]) {
  if (!Array.isArray(input) || input.length < 1 || input.length > importCount) {
    throw new Error("请导入包含 1 至 500 道题的 JSON 数组");
  }
  const seen = new Set(existing.map(fingerprint));
  const added: Question[] = [];
  input.forEach((raw, index) => {
    try {
      const question = readQuestion(raw);
      const key = fingerprint(question);
      if (!seen.has(key)) {
        seen.add(key);
        added.push(question);
      }
    } catch (error) {
      throw new Error("第 " + (index + 1) + " 题，" + (error as Error).message);
    }
  });
  return { added, duplicates: input.length - added.length };
}

export function toggleChoice(type: QuestionType, selected: string[], key: string) {
  if (type !== "multi_choice") return [key];
  return selected.includes(key) ? selected.filter(k => k !== key) : [...selected, key].sort();
}

export function answerText(q: Question, selected: string[]) {
  return q.question_type === "true_false" ? q.options[selected[0]] : selected.join("、");
}
