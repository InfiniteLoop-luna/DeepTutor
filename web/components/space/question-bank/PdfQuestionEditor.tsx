"use client";

import { useState } from "react";
import { ChevronDown, Eye, Pencil, Plus, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import MarkdownRenderer from "@/components/common/MarkdownRenderer";
import { ERROR_CAUSE_LABELS, type ErrorCause, type TextbookCatalog } from "@/lib/notebook-api";
import { editedPdfMarkdown, hasOriginalPdfQuestion, practiceMarkdown } from "@/lib/practice-content";
import { optionIsAnswer } from "@/lib/question-bank-answers";
import {
  pdfCropUrl,
  type ImportTarget,
  type PdfDedupAction,
  type PdfImportQuestion,
  type PdfQuestionType,
} from "@/lib/question-bank-pdf-api";
import { TextbookSectionPicker } from "./BankCurriculum";

const OPTION_KEYS = "ABCDEFGHIJ".split("");

const field = "w-full rounded-lg border border-border bg-background px-2.5 py-2 text-sm text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary/60 disabled:opacity-70";
const label = "block space-y-1 text-xs font-medium";

const QUESTION_TYPE_LABELS: Record<PdfQuestionType, string> = {
  single_choice: "Single Choice",
  multi_choice: "Multiple Select",
  true_false: "True or False",
  fill_blank: "Fill in the Blank",
  short_answer: "Short Answer",
};

function isChoice(type: PdfQuestionType) {
  return type === "single_choice" || type === "multi_choice";
}

export function pdfQuestionHasValidPages(question: PdfImportQuestion, pageCount: number) {
  return Number.isInteger(question.page) && Number.isInteger(question.end_page) &&
    question.page >= 1 && question.end_page >= question.page && question.end_page <= pageCount;
}

export function pdfQuestionHasValidTags(question: PdfImportQuestion) {
  return question.tags.length <= 20 && question.tags.every(tag => Array.from(tag).length <= 100);
}

const MEANINGFUL_STEM = /[\p{L}\p{N}]/u;

export function pdfQuestionCanBeApproved(question: PdfImportQuestion, pageCount: number) {
  return Boolean(
    MEANINGFUL_STEM.test(question.question) &&
      pdfQuestionHasValidPages(question, pageCount) &&
      pdfQuestionHasValidTags(question),
  );
}

function SourceBadge({ source }: { source: PdfImportQuestion["answer_source"] }) {
  const { t } = useTranslation();
  return source ? <span className="ml-2 rounded-full border border-current px-1.5 py-0.5 text-[10px]">
    {t(source === "photo" ? "From original image" : "AI estimate · Please verify")}
  </span> : null;
}

export default function PdfQuestionEditor({
  question,
  pageCount,
  isPhoto = false,
  importTarget = "bank",
  sourceId,
  mistakeSourceId,
  onSolve,
  solving,
  catalog,
  disabled,
  onChange,
}: {
  question: PdfImportQuestion;
  pageCount: number;
  isPhoto?: boolean;
  importTarget?: ImportTarget;
  sourceId?: string;
  mistakeSourceId?: string;
  onSolve?: () => void;
  solving?: boolean;
  catalog: TextbookCatalog | null;
  disabled: boolean;
  onChange: (changes: Partial<PdfImportQuestion>) => void;
}) {
  const figureSourceId = sourceId ?? mistakeSourceId;
  const { t } = useTranslation();
  const [tagsText, setTagsText] = useState(question.tags.join("，"));
  const options: Record<string, string> = Object.keys(question.options).length ? question.options : { A: "", B: "" };
  const nextOption = OPTION_KEYS.find(key => !Object.prototype.hasOwnProperty.call(options, key));
  const previewOptions = isChoice(question.question_type) && !hasOriginalPdfQuestion(question.question)
    ? Object.entries(question.options).sort(([a], [b]) => a.localeCompare(b))
    : [];
  const startOpen = !question.question.trim();
  const changeOptions = (next: Record<string, string>) => {
    onChange({ options: next, question: editedPdfMarkdown(question.question) });
  };

  const dedupMatch = question.status === "pending" ? question.dedup_match : null;
  const resolvedDedupAction =
    !question.dedup_action || question.dedup_action === "auto"
      ? dedupMatch?.suggested_action ??
        (importTarget === "mistakes" ? "merge_mistake" : "merge_existing")
      : question.dedup_action;

  return (
    <div className="min-w-0 space-y-3">
      {dedupMatch && (
        <div
          role="region"
          aria-label={t("Duplicate handling")}
          className="space-y-1.5 rounded-xl border border-amber-300/60 bg-amber-50/40 p-3 text-xs dark:border-amber-900/60 dark:bg-amber-950/20"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-amber-900 dark:text-amber-200">
              {dedupMatch.match_kind === "exact"
                ? t("Same question found in bank (#{{id}})", { id: dedupMatch.entry_id })
                : t("Similar question found in bank (#{{id}} · {{percent}}%)", {
                    id: dedupMatch.entry_id,
                    percent: Math.round(dedupMatch.similarity * 100),
                  })}
            </span>
            <select
              aria-label={t("Duplicate handling")}
              disabled={disabled}
              value={resolvedDedupAction}
              onChange={event =>
                onChange({
                  dedup_action: event.target.value as PdfDedupAction,
                  dedup_target_id: dedupMatch.entry_id,
                })
              }
              className="rounded-md border border-border bg-background px-2 py-1 text-xs text-foreground"
            >
              <option value="merge_mistake">{t("Merge as new mistake attempt")}</option>
              <option value="save_as_variant">{t("Save as variant")}</option>
              <option value="merge_existing">{t("Merge into existing question")}</option>
              <option value="save_new">{t("Save as separate new question")}</option>
            </select>
          </div>
          <p className="line-clamp-2 text-muted-foreground">
            {t("Matched #{{id}}: {{preview}}", {
              id: dedupMatch.entry_id,
              preview: dedupMatch.question_preview,
            })}
          </p>
        </div>
      )}
      <div
        aria-label={t("Rendered preview")}
        className="space-y-3 rounded-xl border border-border bg-muted/20 p-3.5"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
            <Eye size={14} aria-hidden="true" />
            {t("Rendered preview")}
          </span>
          <div className="flex flex-wrap items-center gap-1.5">
            {question.number && (
              <span className="rounded bg-muted px-1.5 py-0.5 font-medium text-foreground">
                {t("No. {{number}}", { number: question.number })}
              </span>
            )}
            <span className="rounded bg-muted px-1.5 py-0.5">
              {t(QUESTION_TYPE_LABELS[question.question_type])}
            </span>
            <span className="rounded bg-muted px-1.5 py-0.5">
              {t(isPhoto ? "Photo {{page}}" : "PDF p. {{page}}", { page: question.page || 1 })}
            </span>
          </div>
        </div>

        <TextbookSectionPicker
          catalog={catalog}
          value={question.textbook_section_id}
          onChange={sectionId => {
            onChange({ textbook_section_id: sectionId });
            return true;
          }}
          disabled={disabled}
        />

        <div className="min-w-0 text-[14px] leading-relaxed text-foreground [overflow-wrap:anywhere]">
          {question.question.trim() ? (
            <MarkdownRenderer
              learningTextSize={16}
              content={practiceMarkdown(question.question)}
              variant="prose"
              className="text-[14px] leading-relaxed [overflow-wrap:anywhere]"
              allowHtml={false}
              enableMath
            />
          ) : (
            <p className="text-xs italic text-muted-foreground">{t("Question stem is empty.")}</p>
          )}
        </div>

        {figureSourceId && question.figure_crop && (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={pdfCropUrl(figureSourceId, question.page, question.figure_crop)} alt={t("Question figure")} className="max-h-48 max-w-full object-contain" />
        )}
        {previewOptions.length > 0 && (
          <div className="space-y-1.5">
            {previewOptions.map(([key, text]) => {
              const isCorrect = optionIsAnswer(key, text, question.correct_answer || "");
              return (
                <div
                  key={key}
                  className={`flex items-start gap-2 rounded-lg border px-2.5 py-1.5 text-[13px] ${
                    isCorrect
                      ? "border-green-200 bg-green-50/70 dark:border-green-900 dark:bg-green-950/25"
                      : "border-transparent bg-background/80"
                  }`}
                >
                  <span
                    className={`mt-px shrink-0 font-semibold ${
                      isCorrect ? "text-green-600 dark:text-green-400" : "text-muted-foreground"
                    }`}
                  >
                    {key}.
                  </span>
                  <div className="min-w-0 flex-1 [overflow-wrap:anywhere]">
                    {text.trim() ? (
                      <MarkdownRenderer
                        learningTextSize={16}
                        content={practiceMarkdown(text)}
                        variant="compact"
                        className="font-sans text-[13px] [&_p:first-child]:mt-0 [&_p:last-child]:mb-0 [&_p]:my-0"
                        allowHtml={false}
                        enableMath
                      />
                    ) : (
                      <span className="text-xs text-muted-foreground">—</span>
                    )}
                  </div>
                  {isCorrect && (
                    <span className="mt-px shrink-0 text-[11px] font-medium text-green-600 dark:text-green-400">
                      ✓
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {question.correct_answer.trim() && (
          <div className="rounded-lg border border-green-200/70 bg-green-50/40 px-2.5 py-2 text-[13px] dark:border-green-900/50 dark:bg-green-950/20">
            <div className="mb-1 text-[11px] font-medium text-green-700 dark:text-green-400">
              {t("Reference Answer")}
              <SourceBadge source={question.answer_source} />
            </div>
            <MarkdownRenderer
              learningTextSize={16}
              content={practiceMarkdown(question.correct_answer)}
              variant="compact"
              className="text-[13px] leading-relaxed [&_p:first-child]:mt-0 [&_p:last-child]:mb-0"
              allowHtml={false}
              enableMath
            />
          </div>
        )}

        {question.explanation.trim() && (
          <div className="rounded-lg border border-blue-200/60 bg-blue-50/30 px-2.5 py-2 text-[13px] dark:border-blue-900/40 dark:bg-blue-950/15">
            <div className="mb-1 text-[11px] font-medium text-blue-600 dark:text-blue-400">
              {t("Explanation")}
              <SourceBadge source={question.explanation_source} />
            </div>
            <MarkdownRenderer
              learningTextSize={16}
              content={practiceMarkdown(question.explanation)}
              variant="prose"
              className="text-[13px] leading-relaxed"
              allowHtml={false}
              enableMath
            />
          </div>
        )}
      </div>

      {mistakeSourceId && (
        <fieldset disabled={disabled || solving} className="space-y-3 rounded-xl border border-border p-3">
          <label className={label}>
            <span>{t("Original incorrect answer")}</span>
            <textarea className={field} rows={3} maxLength={20000} value={question.user_answer ?? ""}
              onChange={event => onChange({ user_answer: event.target.value })} />
          </label>
          {question.answer_crop && (
            // eslint-disable-next-line @next/next/no-img-element
            <img src={pdfCropUrl(mistakeSourceId, question.page, question.answer_crop)} alt={t("Original handwritten work")} className="max-h-36 max-w-full rounded-md border object-contain" />
          )}
          <label className={label}>
            <span>{t("Mistake diagnosis")}</span>
            <textarea className={field} rows={2} maxLength={20000} value={question.ai_judgment ?? ""}
              onChange={event => onChange({ ai_judgment: event.target.value })} />
          </label>
          <div role="group" aria-label={t("Error cause")} className="flex flex-wrap gap-1.5">
            {Object.entries(ERROR_CAUSE_LABELS).map(([key, text]) => {
              const cause = key as ErrorCause;
              const causes = question.error_causes ?? [];
              const selected = causes.includes(cause);
              return <button key={cause} type="button" aria-pressed={selected}
                className={`rounded-full border px-2 py-1 text-xs ${selected ? "border-amber-600 bg-amber-500/10" : "border-border"}`}
                onClick={() => onChange({ error_causes: selected ? causes.filter(value => value !== cause) : [...causes, cause] })}>{t(text)}</button>;
            })}
          </div>
          <button type="button" disabled={!question.question.trim() || !onSolve} onClick={onSolve}
            className="rounded-lg border border-border px-3 py-2 text-xs font-medium hover:bg-muted disabled:opacity-40">
            {t(solving ? "Solving…" : "Recalculate answer and diagnosis")}
          </button>
        </fieldset>
      )}
      <details open={startOpen} className="group rounded-xl border border-border bg-background/60">
        <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-3 py-2 text-xs font-medium text-muted-foreground hover:text-foreground">
          <span className="inline-flex items-center gap-1.5">
            <Pencil size={13} aria-hidden="true" />
            {t("Edit question & LaTeX source")}
          </span>
          <ChevronDown size={14} aria-hidden="true" className="transition-transform group-open:rotate-180" />
        </summary>
        <fieldset disabled={disabled} className="min-w-0 space-y-3 border-t border-border p-3">
      <div className="grid grid-cols-3 gap-2">
        <label className={label}>
          <span>{t("Question number")}</span>
          <input maxLength={80} value={question.number} onChange={event => onChange({ number: event.target.value })} className={field} />
        </label>
        <label className={label}>
          <span>{t(isPhoto ? "Start photo" : "Start page")}</span>
          <input
            type="number"
            min={1}
            max={pageCount}
            value={question.page || ""}
            onChange={event => {
              const page = event.target.valueAsNumber || 0;
              onChange({ page, end_page: Math.max(page, question.end_page), ...(figureSourceId && page !== question.page ? { figure_crop: null, answer_crop: null } : {}) });
            }}
            className={field}
          />
        </label>
        <label className={label}>
          <span>{t(isPhoto ? "End photo" : "End page")}</span>
          <input
            type="number"
            min={question.page || 1}
            max={pageCount}
            value={question.end_page || ""}
            onChange={event => onChange({ end_page: event.target.valueAsNumber || 0 })}
            className={field}
          />
        </label>
      </div>
      <label className={label}>
        <span>{t("Question")}</span>
        <textarea
          rows={5}
          maxLength={20000}
          value={question.question}
          onChange={event => onChange({ question: editedPdfMarkdown(event.target.value) })}
          className={field}
        />
      </label>
      <div className="grid grid-cols-2 gap-2">
        <label className={label}>
          <span>{t("Question type")}</span>
          <select
            value={question.question_type}
            onChange={event => {
              const type = event.target.value as PdfQuestionType;
              onChange({ question_type: type, options: isChoice(type) ? question.options : {} });
            }}
            className={field}
          >
            <option value="single_choice">{t("Single Choice")}</option>
            <option value="multi_choice">{t("Multiple Select")}</option>
            <option value="true_false">{t("True or False")}</option>
            <option value="fill_blank">{t("Fill in the Blank")}</option>
            <option value="short_answer">{t("Short Answer")}</option>
          </select>
        </label>
        <label className={label}>
          <span>{t("Difficulty")}</span>
          <input maxLength={100} value={question.difficulty} onChange={event => onChange({ difficulty: event.target.value })} className={field} />
        </label>
      </div>
      {isChoice(question.question_type) && (
        <div className="space-y-2">
          {Object.entries(options).sort(([a], [b]) => a.localeCompare(b)).map(([key, value]) => (
            <div key={key} className="flex items-center gap-2">
              <span aria-hidden="true" className="w-4 shrink-0 text-center text-xs font-medium text-muted-foreground">{key}</span>
              <input
                aria-label={t("Option {{key}}", { key })}
                maxLength={20000}
                value={value}
                onChange={event => changeOptions({ ...options, [key]: event.target.value })}
                className={field}
              />
              <button
                type="button"
                aria-label={t("Remove option {{key}}", { key })}
                onClick={() => {
                  const next = { ...options };
                  delete next[key];
                  changeOptions(next);
                }}
                disabled={Object.keys(options).length <= 2}
                className="shrink-0 rounded-md p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40"
              >
                <X size={14} />
              </button>
            </div>
          ))}
          {nextOption && Object.keys(options).length < 10 && (
            <button
              type="button"
              onClick={() => changeOptions({ ...options, [nextOption]: "" })}
              className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-xs text-primary hover:bg-primary/10"
            >
              <Plus size={14} />
              {t("Add option")}
            </button>
          )}
        </div>
      )}
      <label className={label}>
        <span>{t("Correct answer")}</span>
        <textarea
          rows={2}
          maxLength={20000}
          value={question.correct_answer}
          onChange={event => onChange({ correct_answer: event.target.value, ...(mistakeSourceId ? { answer_source: "" } : {}) })}
          placeholder={
            isChoice(question.question_type)
              ? t("Optional. Enter option letters, for example A or A,C.")
              : t("Optional. Leave blank if unavailable.")
          }
          className={field}
        />
      </label>
      <label className={label}>
        <span>{t("Explanation")}</span>
        <textarea
          rows={3}
          maxLength={20000}
          value={question.explanation}
          onChange={event => onChange({ explanation: editedPdfMarkdown(event.target.value), ...(mistakeSourceId ? { explanation_source: "" } : {}) })}
          className={field}
        />
      </label>
      <label className={label}>
        <span>{t("Tags")}</span>
        <input
          value={tagsText}
          onChange={event => {
            const value = event.target.value;
            setTagsText(value);
            onChange({ tags: Array.from(new Set(value.split(/[,，;；]/).map(tag => tag.trim()).filter(Boolean))) });
          }}
          placeholder={t("Separate tags with commas.")}
          className={field}
        />
        {!pdfQuestionHasValidTags(question) && (
          <span className="text-destructive">{t("Use up to 20 tags with a maximum of 100 characters each.")}</span>
        )}
      </label>
    </fieldset>
      </details>
    </div>
  );
}
