"use client";

import { useMemo, useRef, useState, type PointerEvent } from "react";
import { ChevronDown, ChevronLeft, ChevronRight, Crop, Pencil, Plus, Trash2, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import MarkdownRenderer from "@/components/common/MarkdownRenderer";
import Modal from "@/components/common/Modal";
import Button from "@/components/ui/Button";
import {
  ERROR_CAUSE_LABELS,
  type ErrorCause,
  type NotebookEntry,
  type NotebookEntryPatch,
  type QuestionPart,
  type QuestionPdfSource,
} from "@/lib/notebook-api";
import { editedPdfMarkdown, practiceMarkdown } from "@/lib/practice-content";
import { optionIsAnswer } from "@/lib/question-bank-answers";
import { pdfCropUrl, type CropBox } from "@/lib/question-bank-pdf-api";

/** Matches the backend cap on ``EntryUpdateRequest.question``. */
const MAX_STEM_LENGTH = 20000;
const OPTION_KEYS = "ABCDEFGHIJ".split("");

type CanonicalType =
  | "single_choice"
  | "multi_choice"
  | "true_false"
  | "fill_blank"
  | "short_answer";

const field =
  "w-full rounded-lg border border-border bg-background px-2.5 py-2 text-sm text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary/60 disabled:opacity-70";

function normalizeEditableType(raw: string | undefined, hasOpts: boolean): CanonicalType {
  const cleaned = (raw ?? "").trim().toLowerCase();
  if (cleaned === "single_choice" || cleaned === "multiple_choice" || cleaned === "mcq" || cleaned === "choice") {
    return "single_choice";
  }
  if (cleaned === "multi_choice" || cleaned === "multiple_select") {
    return "multi_choice";
  }
  if (cleaned === "true_false" || cleaned === "concept") {
    return "true_false";
  }
  if (cleaned === "fill_blank" || cleaned === "fill_in_blank") {
    return "fill_blank";
  }
  if (cleaned === "short_answer" || cleaned === "short" || cleaned === "open" || cleaned === "written" || cleaned === "free_response" || cleaned === "essay") {
    return "short_answer";
  }
  return hasOpts ? "single_choice" : "short_answer";
}

function isChoiceType(kind: CanonicalType): boolean {
  return kind === "single_choice" || kind === "multi_choice";
}

function cleanOptionsMap(raw: Record<string, string>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(raw)) {
    const key = k.trim().toUpperCase();
    const val = v.trim();
    if (key && val) out[key] = val;
  }
  return out;
}

function sameOptions(a: Record<string, string>, b: Record<string, string>): boolean {
  const ca = cleanOptionsMap(a);
  const cb = cleanOptionsMap(b);
  const ka = Object.keys(ca).sort();
  const kb = Object.keys(cb).sort();
  if (ka.length !== kb.length) return false;
  return ka.every((k, i) => k === kb[i] && ca[k] === cb[k]);
}

function sameCauses(a: readonly ErrorCause[], b: readonly ErrorCause[]): boolean {
  const sa = [...new Set(a)].sort();
  const sb = [...new Set(b)].sort();
  return sa.length === sb.length && sa.every((v, i) => v === sb[i]);
}

/**
 * Edit a bank entry in place (stem, question type, options, reference answer,
 * explanation, difficulty, and mistake diagnosis/error causes).
 *
 * Emits a minimal delta PATCH containing only the modified fields so existing
 * review schedules and untouched metadata stay completely undisturbed.
 */
export default function QuestionEntryEditor({
  question,
  entry,
  onClose,
  onSave,
  onSavePatch,
}: {
  question: string;
  entry?: NotebookEntry;
  onClose: () => void;
  onSave?: (question: string) => Promise<boolean>;
  onSavePatch?: (updates: NotebookEntryPatch) => Promise<boolean>;
}) {
  const { t } = useTranslation();

  const initialOptions = useMemo(() => entry?.options ?? {}, [entry?.options]);
  const initialHasOpts = Object.keys(initialOptions).length > 0;
  const initialType = useMemo(
    () => normalizeEditableType(entry?.question_type, initialHasOpts),
    [entry?.question_type, initialHasOpts],
  );
  const initialDifficulty = (entry?.difficulty ?? "").trim().toLowerCase();
  const initialAnswer = entry?.correct_answer ?? "";
  const initialExplanation = entry?.explanation ?? "";
  const initialJudgment = entry?.ai_judgment ?? "";
  const initialCauses = useMemo(() => entry?.error_causes ?? [], [entry?.error_causes]);

  const initialStem = entry?.shared_stem || question;
  const [draft, setDraft] = useState(initialStem);
  const [parts, setParts] = useState<QuestionPart[]>(() => entry?.parts ?? []);
  const partsChanged = JSON.stringify(parts) !== JSON.stringify(entry?.parts ?? []);
  const [questionType, setQuestionType] = useState<CanonicalType>(initialType);
  const [typeTouched, setTypeTouched] = useState(false);
  const [difficulty, setDifficulty] = useState(initialDifficulty);
  const [options, setOptions] = useState<Record<string, string>>(() =>
    Object.keys(initialOptions).length > 0 ? { ...initialOptions } : { A: "", B: "" },
  );
  const [optionsTouched, setOptionsTouched] = useState(false);
  const [correctAnswer, setCorrectAnswer] = useState(initialAnswer);
  const [explanation, setExplanation] = useState(initialExplanation);
  const [aiJudgment, setAiJudgment] = useState(initialJudgment);
  const [errorCauses, setErrorCauses] = useState<ErrorCause[]>(initialCauses);
  const [regradeCurrent, setRegradeCurrent] = useState(false);
  const [saving, setSaving] = useState(false);

  const trimmed = draft.trim();
  const empty = trimmed.length === 0;
  const choiceActive = isChoiceType(questionType);
  const filledOptions = cleanOptionsMap(options);
  const invalidChoiceOptions =
    Boolean(entry && onSavePatch) &&
    (typeTouched || optionsTouched) &&
    choiceActive &&
    Object.keys(filledOptions).length < 2;

  const answerOrOptionsChanged = Boolean(
    entry &&
      onSavePatch &&
      (partsChanged || correctAnswer.trim() !== initialAnswer.trim() ||
        (optionsTouched && !sameOptions(options, initialOptions)) ||
        (typeTouched && questionType !== initialType)),
  );
  const canOfferRegrade = Boolean(answerOrOptionsChanged && entry?.user_answer?.trim());

  const patch = useMemo<NotebookEntryPatch>(() => {
    const delta: NotebookEntryPatch = {};
    if (trimmed !== initialStem.trim()) {
      delta.question = editedPdfMarkdown(trimmed);
    }
    if (!entry || !onSavePatch) {
      return delta;
    }
    if (partsChanged) delta.parts = parts;
    if (typeTouched && questionType !== initialType) {
      delta.question_type = questionType;
    }
    if (optionsTouched || (typeTouched && choiceActive !== isChoiceType(initialType))) {
      const nextOpts = choiceActive ? filledOptions : {};
      if (!sameOptions(nextOpts, initialOptions)) {
        delta.options = nextOpts;
      }
    }
    if (correctAnswer.trim() !== initialAnswer.trim()) {
      delta.correct_answer = correctAnswer.trim();
    }
    if (explanation.trim() !== initialExplanation.trim()) {
      delta.explanation = editedPdfMarkdown(explanation.trim());
    }
    if (difficulty !== initialDifficulty) {
      delta.difficulty = difficulty;
    }
    if (aiJudgment.trim() !== initialJudgment.trim()) {
      delta.ai_judgment = aiJudgment.trim();
    }
    if (!sameCauses(errorCauses, initialCauses)) {
      delta.error_causes = errorCauses;
    }
    if (canOfferRegrade && regradeCurrent && Object.keys(delta).length > 0) {
      delta.regrade_current = true;
    }
    return delta;
  }, [
    trimmed,
    initialStem,
    parts,
    partsChanged,
    entry,
    onSavePatch,
    typeTouched,
    questionType,
    initialType,
    optionsTouched,
    choiceActive,
    filledOptions,
    initialOptions,
    correctAnswer,
    initialAnswer,
    explanation,
    initialExplanation,
    difficulty,
    initialDifficulty,
    aiJudgment,
    initialJudgment,
    errorCauses,
    initialCauses,
    canOfferRegrade,
    regradeCurrent,
  ]);

  const changed = Object.keys(patch).length > 0;
  const canSave = !saving && changed && !empty && !invalidChoiceOptions &&
    parts.every(part => part.question.trim() && part.points > 0 && part.points <= 10000);
  const nextOptionKey = OPTION_KEYS.find(k => !Object.prototype.hasOwnProperty.call(options, k));

  const save = async () => {
    if (!canSave) return;
    setSaving(true);
    try {
      let ok = false;
      if (onSavePatch) {
        ok = await onSavePatch(patch);
      } else if (onSave && patch.question !== undefined) {
        ok = await onSave(patch.question);
      }
      if (ok) onClose();
    } finally {
      setSaving(false);
    }
  };

  const fullMode = Boolean(entry && onSavePatch);
  const startDetailsOpen = Boolean(
    fullMode &&
      (isChoiceType(initialType) ||
        initialAnswer.trim() ||
        initialExplanation.trim() ||
        initialCauses.length > 0),
  );

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={t("Edit question stem")}
      titleIcon={<Pencil className="h-[18px] w-[18px]" />}
      width="xl"
      closeOnBackdrop={!saving}
      closeOnEscape={!saving}
      showCloseButton={!saving}
      footer={
        <div className="flex items-center justify-end gap-2">
          <Button variant="ghost" size="sm" onClick={onClose} disabled={saving}>
            {t("Cancel")}
          </Button>
          <Button
            variant="primary"
            size="sm"
            onClick={() => void save()}
            disabled={!canSave}
            loading={saving}
          >
            {t("Save changes")}
          </Button>
        </div>
      }
    >
      <div className="max-h-[75vh] space-y-4 overflow-y-auto px-5 py-5">
        <p className="text-[12px] leading-relaxed text-[var(--muted-foreground)]">
          {t("Your original answer, diagnosis and review history stay unchanged.")}
        </p>

        <label className="block space-y-1 text-xs font-medium">
          <span>{t("Question")}</span>
          <textarea
            data-autofocus
            value={draft}
            rows={6}
            maxLength={MAX_STEM_LENGTH}
            onChange={event => setDraft(event.target.value)}
            aria-invalid={empty || undefined}
            aria-describedby={empty ? "question-stem-error" : undefined}
            className={field}
          />
        </label>
        {empty && (
          <p id="question-stem-error" role="alert" className="text-xs text-destructive">
            {t("Question stem cannot be empty.")}
          </p>
        )}

        {!!entry?.pdf_sources?.length && (
          <SourceFigureCropper
            sources={entry.pdf_sources}
            draft={draft}
            onChangeDraft={setDraft}
            disabled={saving}
          />
        )}

        {fullMode && (
          <details
            open={startDetailsOpen}
            className="group rounded-xl border border-[var(--border)] bg-[var(--muted)]/15"
          >
            <summary className="flex cursor-pointer list-none items-center justify-between px-3.5 py-2.5 text-xs font-medium text-[var(--foreground)]">
              <span>{t("Answer key, options, explanation & mistake tags")}</span>
              <ChevronDown className="h-4 w-4 text-[var(--muted-foreground)] transition-transform group-open:rotate-180" />
            </summary>

            <div className="space-y-3.5 border-t border-[var(--border)] p-3.5">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                {!parts.length && <label className="block space-y-1 text-xs font-medium">
                  <span>{t("Question type")}</span>
                  <select
                    value={questionType}
                    onChange={event => {
                      setQuestionType(event.target.value as CanonicalType);
                      setTypeTouched(true);
                    }}
                    className={field}
                  >
                    <option value="single_choice">{t("Single Choice")}</option>
                    <option value="multi_choice">{t("Multiple Select")}</option>
                    <option value="true_false">{t("True or False")}</option>
                    <option value="fill_blank">{t("Fill in the Blank")}</option>
                    <option value="short_answer">{t("Short Answer")}</option>
                  </select>
                </label>}

                <label className="block space-y-1 text-xs font-medium">
                  <span>{t("Difficulty")}</span>
                  <select
                    value={difficulty}
                    onChange={event => setDifficulty(event.target.value)}
                    className={field}
                  >
                    <option value="">{t("Unspecified")}</option>
                    <option value="easy">{t("Easy")}</option>
                    <option value="medium">{t("Medium")}</option>
                    <option value="hard">{t("Hard")}</option>
                  </select>
                </label>
              </div>

              {choiceActive && (
                <div className="space-y-2">
                  <span className="block text-xs font-medium">{t("Options")}</span>
                  {Object.entries(options)
                    .sort(([a], [b]) => a.localeCompare(b))
                    .map(([key, value]) => (
                      <div key={key} className="flex items-center gap-2">
                        <span className="w-5 shrink-0 text-center text-xs font-semibold text-[var(--muted-foreground)]">
                          {key}.
                        </span>
                        <input
                          aria-label={t("Option {{key}}", { key })}
                          maxLength={MAX_STEM_LENGTH}
                          value={value}
                          onChange={event => {
                            setOptions(prev => ({ ...prev, [key]: event.target.value }));
                            setOptionsTouched(true);
                          }}
                          className={field}
                        />
                        <button
                          type="button"
                          aria-label={t("Remove option {{key}}", { key })}
                          disabled={Object.keys(options).length <= 2}
                          onClick={() => {
                            setOptions(prev => {
                              const next = { ...prev };
                              delete next[key];
                              return next;
                            });
                            setOptionsTouched(true);
                          }}
                          className="shrink-0 rounded-md p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)] disabled:opacity-40"
                        >
                          <X className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    ))}
                  {invalidChoiceOptions && (
                    <p role="alert" className="text-xs text-destructive">
                      {t("Choice questions need at least two non-empty options.")}
                    </p>
                  )}
                  {nextOptionKey && Object.keys(options).length < 10 && (
                    <button
                      type="button"
                      onClick={() => {
                        setOptions(prev => ({ ...prev, [nextOptionKey]: "" }));
                        setOptionsTouched(true);
                      }}
                      className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-[var(--primary)] hover:bg-[var(--primary)]/10"
                    >
                      <Plus className="h-3.5 w-3.5" />
                      {t("Add option")}
                    </button>
                  )}
                </div>
              )}

              {parts.length ? parts.map((part, index) => (
                <PartEditor key={index} part={part} number={index + 1}
                  update={patch => setParts(current => current.map((p, i) => i === index ? { ...p, ...patch } : p))}
                />
              )) : <label className="block space-y-1 text-xs font-medium">
                <span>{t("Reference Answer")}</span>
                <textarea
                  rows={2}
                  maxLength={MAX_STEM_LENGTH}
                  value={correctAnswer}
                  onChange={event => setCorrectAnswer(event.target.value)}
                  placeholder={
                    choiceActive
                      ? t("Enter option letter(s), e.g. B or A,C")
                      : questionType === "true_false"
                        ? t("Enter true or false")
                        : t("Reference answer (supports LaTeX $...$)")
                  }
                  className={field}
                />
              </label>}

              {canOfferRegrade && (
                <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-amber-300/60 bg-amber-50/40 px-3 py-2 text-xs text-amber-900 dark:border-amber-900/50 dark:bg-amber-950/20 dark:text-amber-200">
                  <input
                    type="checkbox"
                    checked={regradeCurrent}
                    onChange={event => setRegradeCurrent(event.target.checked)}
                    className="accent-[var(--primary)]"
                  />
                  <span>
                    {t("Re-grade my saved answer against the updated reference answer")}
                  </span>
                </label>
              )}

              {!parts.length && <label className="block space-y-1 text-xs font-medium">
                <span>{t("Explanation")}</span>
                <textarea
                  rows={4}
                  maxLength={MAX_STEM_LENGTH}
                  value={explanation}
                  onChange={event => setExplanation(event.target.value)}
                  placeholder={t("Worked solution or key takeaways…")}
                  className={field}
                />
              </label>}

              <div className="space-y-1.5">
                <span className="block text-xs font-medium">{t("Error cause")}</span>
                <div role="group" aria-label={t("Error cause")} className="flex flex-wrap gap-1.5">
                  {(Object.entries(ERROR_CAUSE_LABELS) as [ErrorCause, string][]).map(
                    ([cause, labelText]) => {
                      const active = errorCauses.includes(cause);
                      return (
                        <button
                          key={cause}
                          type="button"
                          aria-pressed={active}
                          onClick={() =>
                            setErrorCauses(prev =>
                              active ? prev.filter(item => item !== cause) : [...prev, cause],
                            )
                          }
                          className={`rounded-full border px-2.5 py-1 text-xs transition-colors ${
                            active
                              ? "border-amber-600 bg-amber-500/15 font-medium text-amber-900 dark:text-amber-200"
                              : "border-[var(--border)] bg-background text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
                          }`}
                        >
                          {t(labelText)}
                        </button>
                      );
                    },
                  )}
                </div>
              </div>

              <label className="block space-y-1 text-xs font-medium">
                <span>{t("Mistake diagnosis")}</span>
                <textarea
                  rows={2}
                  maxLength={MAX_STEM_LENGTH}
                  value={aiJudgment}
                  onChange={event => setAiJudgment(event.target.value)}
                  placeholder={t("Optional diagnosis note for this mistake…")}
                  className={field}
                />
              </label>
            </div>
          </details>
        )}

        <div>
          <p className="mb-1 text-xs font-medium text-[var(--muted-foreground)]">
            {t("Preview")}
          </p>
          <div className="min-h-[4rem] space-y-2.5 rounded-xl border border-[var(--border)] bg-[var(--muted)]/20 px-3 py-2.5">
            {empty ? (
              <p className="text-xs italic text-[var(--muted-foreground)]">—</p>
            ) : (
              <MarkdownRenderer
                learningTextSize={16}
                content={practiceMarkdown(editedPdfMarkdown(draft))}
                variant="prose"
                className="text-[14px] leading-relaxed [overflow-wrap:anywhere]"
                allowHtml={false}
                enableMath
              />
            )}
            {fullMode && choiceActive && Object.keys(filledOptions).length > 0 && (
              <div className="space-y-1 pt-1">
                {Object.entries(filledOptions)
                  .sort(([a], [b]) => a.localeCompare(b))
                  .map(([key, text]) => {
                    const right = optionIsAnswer(key, text, correctAnswer);
                    return (
                      <div
                        key={key}
                        className={`flex items-start gap-2 rounded-lg border px-2.5 py-1 text-xs ${
                          right
                            ? "border-green-200 bg-green-50/70 dark:border-green-900 dark:bg-green-950/25"
                            : "border-transparent bg-background/70"
                        }`}
                      >
                        <span className="font-semibold">{key}.</span>
                        <div className="min-w-0 flex-1">
                          <MarkdownRenderer
                            learningTextSize={16}
                            content={practiceMarkdown(text)}
                            variant="compact"
                            className="text-xs [&_p]:my-0"
                            allowHtml={false}
                            enableMath
                          />
                        </div>
                      </div>
                    );
                  })}
              </div>
            )}
          </div>
        </div>
      </div>
    </Modal>
  );
}

function PartEditor({ part, number, update }: {
  part: QuestionPart;
  number: number;
  update: (patch: Partial<QuestionPart>) => void;
}) {
  const { t } = useTranslation();
  const [topics, setTopics] = useState(() => part.knowledge_points.join(", "));
  return (
    <fieldset className="space-y-2 rounded-lg border border-border p-3 text-xs">
      <legend className="px-1 font-medium">{t("Part {{number}}", { number })}</legend>
      <label className="block">{t("Question")}
        <textarea className={field} value={part.question} maxLength={MAX_STEM_LENGTH}
          onChange={e => update({ question: e.target.value })} />
      </label>
      {Object.entries(part.options).map(([key, value]) => (
        <label key={key} className="flex items-center gap-2">{key}
          <input className={field} value={value}
            onChange={e => update({ options: { ...part.options, [key]: e.target.value } })} />
        </label>
      ))}
      <div className="grid grid-cols-[1fr_6rem] gap-3">
        <label>{t("Reference Answer")}
          <input className={field} value={part.correct_answer}
            onChange={e => update({ correct_answer: e.target.value })} />
        </label>
        <label>{t("practiceSet.points")}
          <input type="number" min="0" max="10000" step="any" className={field} value={part.points || ""}
            onChange={e => update({ points: Number(e.target.value) })} />
        </label>
      </div>
      <label className="block">{t("Explanation")}
        <textarea className={field} value={part.explanation}
          onChange={e => update({ explanation: e.target.value })} />
      </label>
      <label className="block">{t("guidedLearning.knowledgePointsLabel")}
        <input className={field} value={topics} onChange={e => {
          setTopics(e.target.value);
          update({ knowledge_points: e.target.value.split(/[,，]/).map(t => t.trim()).filter(Boolean) });
        }} />
      </label>
    </fieldset>
  );
}

const EMBEDDED_FIGURE_CROP_RE =
  /!\[([^\]]*)\]\(\/api\/question-notebook\/practice\/pdf-imports\/([a-f0-9]{32})\/crop\/(\d+)\/(\d+)\/(\d+)\/(\d+)\/(\d+)(?:\?[^)]*)?\)/;

function parseDraftFigureCrop(draft: string): {
  docId: string;
  page: number;
  box: CropBox;
} | null {
  const match = EMBEDDED_FIGURE_CROP_RE.exec(draft);
  if (!match) return null;
  const page = Number(match[3]);
  const box: CropBox = [Number(match[4]), Number(match[5]), Number(match[6]), Number(match[7])];
  if (!Number.isFinite(page) || page < 1 || box.some(v => !Number.isFinite(v))) return null;
  return { docId: match[2], page, box };
}

function upsertDraftFigureCrop(draft: string, docId: string, page: number, box: CropBox): string {
  const link = `/api/question-notebook/practice/pdf-imports/${docId}/crop/${page}/${box.join("/")}`;
  const tag = `![Question figure](${link})`;
  if (EMBEDDED_FIGURE_CROP_RE.test(draft)) {
    return draft.replace(EMBEDDED_FIGURE_CROP_RE, tag);
  }
  return `${draft.trimEnd()}\n\n${tag}`;
}

function removeDraftFigureCrop(draft: string): string {
  return draft
    .replace(
      /\n*!\[[^\]]*\]\(\/api\/question-notebook\/practice\/pdf-imports\/[a-f0-9]{32}\/crop\/\d+\/\d+\/\d+\/\d+\/\d+(?:\?[^)]*)?\)\n*/g,
      "\n\n",
    )
    .trim();
}

function SourceFigureCropper({
  sources,
  draft,
  onChangeDraft,
  disabled,
}: {
  sources: QuestionPdfSource[];
  draft: string;
  onChangeDraft: (next: string) => void;
  disabled: boolean;
}) {
  const { t } = useTranslation();
  const parsed = useMemo(() => parseDraftFigureCrop(draft), [draft]);
  const primarySource =
    sources.find(item => item.document_id === parsed?.docId) ?? sources[0];
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState<number>(() => parsed?.page ?? primarySource.page ?? 1);
  const [pageFailed, setPageFailed] = useState(false);
  const startRef = useRef<[number, number] | null>(null);
  const [draggingBox, setDraggingBox] = useState<CropBox | null>(null);

  const activeBox =
    draggingBox ??
    (parsed && parsed.docId === primarySource.document_id && parsed.page === page
      ? parsed.box
      : null);

  function point(event: PointerEvent<HTMLDivElement>): [number, number] {
    const rect = event.currentTarget.getBoundingClientRect();
    const clamp = (value: number) => Math.round(Math.min(1, Math.max(0, value)) * 1000);
    return [
      clamp((event.clientX - rect.left) / rect.width),
      clamp((event.clientY - rect.top) / rect.height),
    ];
  }

  function rectangle(event: PointerEvent<HTMLDivElement>): CropBox {
    const [x0, y0] = startRef.current!;
    const [x1, y1] = point(event);
    return [Math.min(x0, x1), Math.min(y0, y1), Math.max(x0, x1), Math.max(y0, y1)];
  }

  const changePage = (nextPage: number) => {
    if (nextPage < 1) return;
    setPageFailed(false);
    setPage(nextPage);
  };

  return (
    <div className="space-y-2.5 rounded-xl border border-[var(--border)] bg-[var(--muted)]/15 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs font-medium text-[var(--foreground)]">
          <Crop className="h-3.5 w-3.5 text-[var(--primary)]" />
          <span>{t("Question figure")}</span>
          <span className="text-[11px] font-normal text-[var(--muted-foreground)]">
            ({primarySource.filename})
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={disabled}
            onClick={() => setOpen(prev => !prev)}
            className="inline-flex items-center gap-1 rounded-md border border-[var(--border)] bg-background px-2.5 py-1 text-xs font-medium text-[var(--foreground)] hover:bg-[var(--muted)] disabled:opacity-40"
          >
            <Crop className="h-3 w-3" />
            {t(open ? "Hide original image" : "Re-crop figure from original")}
          </button>
          {parsed && (
            <button
              type="button"
              disabled={disabled}
              onClick={() => onChangeDraft(removeDraftFigureCrop(draft))}
              className="inline-flex items-center gap-1 rounded-md border border-[var(--border)] bg-background px-2 py-1 text-xs text-destructive hover:bg-destructive/10 disabled:opacity-40"
            >
              <Trash2 className="h-3 w-3" />
              {t("Remove figure")}
            </button>
          )}
        </div>
      </div>

      {parsed && !open && (
        <div className="rounded-lg border border-[var(--border)] bg-background/80 p-2">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src={pdfCropUrl(parsed.docId, parsed.page, parsed.box)}
            alt={t("Question figure")}
            className="max-h-40 max-w-full object-contain"
          />
        </div>
      )}

      {open && (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--muted-foreground)]">
            <span>{t("Drag on the original image below to frame the complete diagram.")}</span>
            <div className="flex items-center gap-1">
              <button
                type="button"
                aria-label={t("Previous page")}
                disabled={disabled || page <= 1}
                onClick={() => changePage(page - 1)}
                className="rounded border border-[var(--border)] bg-background p-1 hover:bg-[var(--muted)] disabled:opacity-40"
              >
                <ChevronLeft className="h-3.5 w-3.5" />
              </button>
              <span className="px-1.5 font-medium text-[var(--foreground)]">
                {t(
                  primarySource.source_kind === "photo" ? "Photo {{page}}" : "PDF p. {{page}}",
                  { page },
                )}
              </span>
              <button
                type="button"
                aria-label={t("Next page")}
                disabled={disabled || pageFailed}
                onClick={() => changePage(page + 1)}
                className="rounded border border-[var(--border)] bg-background p-1 hover:bg-[var(--muted)] disabled:opacity-40"
              >
                <ChevronRight className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>

          <div className="max-h-[48vh] overflow-auto rounded-lg border border-[var(--border)] bg-background p-2">
            {pageFailed ? (
              <p className="py-6 text-center text-xs text-[var(--muted-foreground)]">
                {t("No more pages in this source.")}
              </p>
            ) : (
              <div className="relative mx-auto w-fit max-w-full select-none">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src={pdfCropUrl(primarySource.document_id, page, [0, 0, 1000, 1000])}
                  alt={t("Original photos")}
                  draggable={false}
                  onError={() => setPageFailed(true)}
                  className="mx-auto block h-auto max-w-full"
                />
                <div
                  role="application"
                  aria-label={t("Select question figure")}
                  className={`absolute inset-0 ${disabled ? "pointer-events-none" : "touch-none cursor-crosshair"}`}
                  onPointerDown={event => {
                    if (disabled || !event.isPrimary || event.button !== 0) return;
                    event.currentTarget.setPointerCapture(event.pointerId);
                    startRef.current = point(event);
                    setDraggingBox(rectangle(event));
                  }}
                  onPointerMove={event => {
                    if (event.isPrimary && startRef.current) {
                      setDraggingBox(rectangle(event));
                    }
                  }}
                  onPointerCancel={() => {
                    startRef.current = null;
                    setDraggingBox(null);
                  }}
                  onPointerUp={event => {
                    if (!event.isPrimary || !startRef.current) return;
                    const box = rectangle(event);
                    startRef.current = null;
                    setDraggingBox(null);
                    if (box[2] - box[0] >= 10 && box[3] - box[1] >= 10) {
                      onChangeDraft(
                        upsertDraftFigureCrop(draft, primarySource.document_id, page, box),
                      );
                    }
                  }}
                >
                  {activeBox && (
                    <div
                      aria-label={t("Question figure")}
                      className="pointer-events-none absolute border-2 border-blue-500 bg-blue-500/15"
                      style={{
                        left: `${activeBox[0] / 10}%`,
                        top: `${activeBox[1] / 10}%`,
                        width: `${(activeBox[2] - activeBox[0]) / 10}%`,
                        height: `${(activeBox[3] - activeBox[1]) / 10}%`,
                      }}
                    />
                  )}
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
