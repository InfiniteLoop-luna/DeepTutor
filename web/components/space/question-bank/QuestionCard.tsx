"use client";

import { useState } from "react";
import dynamic from "next/dynamic";
import MarkdownRenderer from "@/components/common/MarkdownRenderer";
import Link from "next/link";
import { useTranslation } from "react-i18next";
import {
  Bookmark,
  BookOpen,
  CheckCheck,
  ExternalLink,
  GitBranch,
  Lightbulb,
  MessageSquare,
  Pencil,
  Play,
  RotateCcw,
  Search,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import {
  ERROR_CAUSE_LABELS,
  VARIANT_TIER_LABELS,
  type NotebookCategory,
  type NotebookEntry,
  type NotebookEntryPatch,
  type TextbookCatalog,
} from "@/lib/notebook-api";
import { questionImportSourceUrl } from "@/lib/question-bank-pdf-api";
import { optionIsAnswer, questionResult, questionResultBadge } from "@/lib/question-bank-answers";
import { bookRoute, masterySessionRoute, masteryTopicRoute } from "@/lib/learning-routes";
import { setPendingPrompt } from "@/lib/pending-prompt";
import { choiceAnswerKeys } from "@/lib/question-editor";
import { scopedUrl } from "@/lib/workspace-scope";
import CategoryMenu from "./CategoryMenu";
import { NotebookAnswerImages } from "./NotebookAnswerImages";
import QuestionEntryEditor from "./QuestionEntryEditor";
import QuestionVariantsDialog from "./QuestionVariantsDialog";
import { displayPracticeAnswer, hasOriginalPdfQuestion, practiceMarkdown } from "@/lib/practice-content";
import Tooltip from "@/shared/ui/Tooltip";
import { findTextbookSection, TextbookSectionPicker } from "./BankCurriculum";

const QuestionLessonDialog = dynamic(
  () => import("@/components/video-lesson/QuestionLessonDialog"),
  {
    ssr: false,
  },
);

const DIFFICULTY_LABELS: Record<string, string> = { easy: "Easy", medium: "Medium", hard: "Hard" };

const SOURCE_LABELS: Record<NotebookEntry["source"], string> = {
  deep_question: "Deep Question",
  mastery_path: "Mastery Path",
  immersive_reading: "Immersive Reading",
  book: "Book",
  partner_chat: "Partner Chat",
  chat: "Chat",
  manual: "Manual",
  import: "Imported",
};

const ASSESSMENT_TYPE_LABELS: Record<string, string> = {
  quiz: "Quiz",
  focus_check: "Focus Check",
  qualitative: "Qualitative",
  review: "Review",
};

const QUESTION_TYPE_LABELS: Record<string, string> = {
  choice: "Single Choice",
  short: "Short Answer",
  open: "Short Answer",
  written: "Written Answer",
  concept: "Concept Check",
  fill_in_blank: "Fill in the Blank",
  single_choice: "Single Choice",
  multiple_choice: "Single Choice",
  mcq: "Single Choice",
  multi_choice: "Multiple Select",
  multiple_select: "Multiple Select",
  true_false: "True or False",
  fill_blank: "Fill in the Blank",
  short_answer: "Short Answer",
  multipart: "Multipart question",
  free_response: "Short Answer",
  essay: "Short Answer",
  coding: "Coding",
};

const TREND_LABELS: Record<NotebookEntry["score_trend"], string> = {
  new: "First Attempt",
  improved: "Improved",
  declined: "Declined",
  unchanged: "Unchanged",
};

interface QuestionCardProps {
  entry: NotebookEntry;
  mistakesOnly?: boolean;
  /** The list the card is in, so the editor can lead back to it. */
  listQuery?: string;
  collapseAnswers?: boolean;
  categories: NotebookCategory[];
  selected: boolean;
  disabled: boolean;
  onToggleSelected: () => void;
  onToggleBookmark: () => void;
  onToggleResolved: () => void;
  onDelete: () => void;
  onFile: (categoryId: number) => Promise<boolean>;
  onUnfile: (categoryId: number) => Promise<boolean>;
  onCreateAndFile: (name: string) => Promise<boolean>;
  /** Omit to hide the question editor (read-only surfaces). */
  onSaveQuestionStem?: (question: string) => Promise<boolean>;
  onSaveEntryPatch?: (updates: NotebookEntryPatch) => Promise<boolean>;
  /** Called after AI variants are filed, so the list can refresh. */
  onVariantsSaved?: (ids: number[]) => void;
  onPracticeVariants?: (ids: number[]) => void;
  onViewFamily?: (rootId: number) => void;
  onFindSimilar?: (entryId: number) => void;
  curriculum?: TextbookCatalog | null;
  onAssignTextbook?: (id: string) => Promise<boolean>;
}

function AnswerBlock({
  label,
  body,
  tone,
  isCode,
}: {
  label: string;
  body: string;
  tone: "correct" | "wrong" | "neutral";
  isCode: boolean;
}) {
  const toneClass =
    tone === "wrong"
      ? "border-red-200/60 bg-red-50/40 dark:border-red-900/40 dark:bg-red-950/15"
      : tone === "correct"
        ? "border-green-200/60 bg-green-50/40 dark:border-green-900/40 dark:bg-green-950/15"
        : "border-[var(--border)] bg-[var(--muted)]/30";
  const labelClass =
    tone === "wrong"
      ? "text-red-500 dark:text-red-400"
      : tone === "correct"
        ? "text-green-600 dark:text-green-400"
        : "text-[var(--muted-foreground)]";

  return (
    <div className={`rounded-lg border px-3 py-2 ${toneClass}`}>
      <div className={`mb-1 text-[10.5px] font-medium uppercase tracking-wide ${labelClass}`}>
        {label}
      </div>
      <div className="text-[13px] text-[var(--foreground)]">
        {body ? (
          <MarkdownRenderer
            learningTextSize={16}
            content={
              isCode && !body.trimStart().startsWith("```") ? `\`\`\`python\n${body}\n\`\`\`` : body
            }
            variant="prose"
            className="text-[13px] leading-relaxed"
            enableMath
          />
        ) : (
          <span className="text-[var(--muted-foreground)]">—</span>
        )}
      </div>
    </div>
  );
}

/**
 * One bank entry.
 *
 * Reading comes first — question, what was answered, what was right — and
 * the organising controls sit in the header where they are reachable
 * without scrolling past the explanation.
 */
export default function QuestionCard({
  entry,
  mistakesOnly = false,
  listQuery = "",
  collapseAnswers = false,
  categories,
  selected,
  disabled,
  onToggleSelected,
  onToggleBookmark,
  onToggleResolved,
  onDelete,
  onFile,
  onUnfile,
  onCreateAndFile,
  onSaveQuestionStem,
  onSaveEntryPatch,
  onVariantsSaved,
  onPracticeVariants,
  onViewFamily,
  onFindSimilar,
  curriculum,
  onAssignTextbook,
}: QuestionCardProps) {
  const { t } = useTranslation();
  const originalPdf = hasOriginalPdfQuestion(entry.question);
  const collapse = collapseAnswers || originalPdf;
  const [answersVisible, setAnswersVisible] = useState(!collapse);
  const [lessonOpen, setLessonOpen] = useState(false);
  const [stemEditorOpen, setStemEditorOpen] = useState(false);
  const [variantsOpen, setVariantsOpen] = useState(false);
  const textbook = findTextbookSection(curriculum ?? null, entry.textbook_section_id ?? "");
  const options = entry.options || {};
  const hasOptions = Object.keys(options).length > 0;
  const answers =
    answersVisible && hasOptions ? choiceAnswerKeys(entry.correct_answer || "", options, true) : [];
  const multi =
    entry.question_type === "multi_choice" ||
    entry.question_type === "multiple_select" ||
    answers.length > 1;
  const picks =
    multi && answersVisible ? choiceAnswerKeys(entry.user_answer || "", options, true) : [];
  const isCode = entry.question_type === "coding";
  const filed = entry.categories || [];
  const result = questionResult(entry);
  const badge = questionResultBadge(entry);
  const showReviewState =
    !!entry.practice?.is_mistake || mistakesOnly || result === "incorrect" || result === "partial";
  const requiresTransfer = !!entry.practice?.requires_transfer;
  const resolveLabel = requiresTransfer
    ? t("Variant check required")
    : entry.resolved ? t("Reopen Review") : t("Mark Resolved");
  const hasConversationSession =
    !!entry.session_id &&
    !entry.session_id.startsWith("reading-notebook:") &&
    !entry.session_id.startsWith("partner-notebook:");
  const independentProvenance =
    !entry.pdf_sources?.length &&
    !hasConversationSession &&
    entry.source !== "book" &&
    entry.source !== "immersive_reading" &&
    entry.source !== "mastery_path" &&
    entry.source !== "manual"
      ? entry.material_title ||
        entry.section_title ||
        (entry.source === "partner_chat" ? entry.session_title : "") ||
        entry.origin_ref ||
        ""
      : "";

  return (
    <li
      className={`group rounded-xl border bg-[var(--card)] px-4 py-3.5 transition-all ${
        selected
          ? "border-[var(--primary)]/50 shadow-sm ring-1 ring-[var(--primary)]/20"
          : "border-[var(--border)] hover:border-[var(--border)] hover:shadow-sm"
      } ${disabled ? "pointer-events-none opacity-50" : ""}`}
    >
      <div className="flex items-start gap-3">
        <input
          type="checkbox"
          checked={selected}
          onChange={onToggleSelected}
          aria-label={t("Select")}
          className="size-5 shrink-0 cursor-pointer accent-[var(--primary)]"
        />

        <div className="min-w-0 flex-1">
          {curriculum && onAssignTextbook && (
            <div className="mb-2.5">
              <TextbookSectionPicker
                catalog={curriculum}
                value={entry.textbook_section_id ?? ""}
                onChange={onAssignTextbook}
                disabled={disabled}
              />
            </div>
          )}
          <div className="mb-1.5 flex flex-wrap items-center gap-1.5">
            <span
              className={`rounded-md px-1.5 py-0.5 text-[10px] font-semibold ${badge.className}`}
            >
              {t(badge.label)}
            </span>
            {(entry.lineage_relation === "variant" || entry.parent_entry_id) && (
              <button
                type="button"
                disabled={!entry.parent_entry_id || !onViewFamily}
                onClick={() => {
                  if (entry.parent_entry_id && onViewFamily) onViewFamily(entry.parent_entry_id);
                }}
                className={`inline-flex items-center gap-1 rounded-md bg-indigo-500/10 px-1.5 py-0.5 text-[10.5px] font-medium text-indigo-700 dark:text-indigo-300 ${
                  entry.parent_entry_id && onViewFamily ? "cursor-pointer hover:bg-indigo-500/20" : ""
                }`}
              >
                <GitBranch className="h-3 w-3" />
                {t("Variant")}
                {entry.variant_tier
                  ? ` · ${t(VARIANT_TIER_LABELS[entry.variant_tier] || entry.variant_tier)}`
                  : ""}
                {entry.parent_entry_id ? ` (#${entry.parent_entry_id})` : ""}
              </button>
            )}
            {entry.error_causes?.map(cause => (
              <span key={cause} className="rounded-md bg-amber-500/10 px-1.5 py-0.5 text-[11px] text-amber-800 dark:text-amber-300">
                {t(ERROR_CAUSE_LABELS[cause])}
              </span>
            ))}
            {entry.difficulty && (
              <span
                className={`rounded-md px-1.5 py-0.5 text-[10px] font-medium uppercase ${
                  entry.difficulty === "hard"
                    ? "bg-red-50 text-red-600 dark:bg-red-950/30 dark:text-red-400"
                    : entry.difficulty === "medium"
                      ? "bg-amber-50 text-amber-600 dark:bg-amber-950/30 dark:text-amber-400"
                      : "bg-green-50 text-green-600 dark:bg-green-950/30 dark:text-green-400"
                }`}
              >
                {t(DIFFICULTY_LABELS[entry.difficulty] ?? entry.difficulty)}
              </span>
            )}
            {entry.question_type && (
              <span className="rounded-md bg-[var(--muted)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--muted-foreground)]">
                {t(QUESTION_TYPE_LABELS[entry.question_type] || entry.question_type)}
              </span>
            )}
            <span className="rounded-md bg-[var(--muted)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--muted-foreground)]">
              {t(SOURCE_LABELS[entry.source] || "Unknown Source")}
            </span>
            {entry.assessment_type && ASSESSMENT_TYPE_LABELS[entry.assessment_type] ? (
              <span className="rounded-md bg-[var(--muted)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--muted-foreground)]">
                {t(ASSESSMENT_TYPE_LABELS[entry.assessment_type])}
              </span>
            ) : null}
            {entry.score_trend && (
              <span className="rounded-md bg-[var(--muted)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--muted-foreground)]">
                {t(TREND_LABELS[entry.score_trend] || "First Attempt")}
              </span>
            )}
            {showReviewState && (
              <span
                className={`rounded-md px-1.5 py-0.5 text-[10px] font-semibold ${
                  entry.resolved
                    ? "bg-green-100 text-green-700 dark:bg-green-950/30 dark:text-green-400"
                    : "bg-amber-100 text-amber-700 dark:bg-amber-950/30 dark:text-amber-400"
                }`}
              >
                {requiresTransfer ? resolveLabel : entry.resolved ? t("Resolved") : t("Needs Review")}
              </span>
            )}
            {(entry.practice?.due_reason === "mastery_pass" ||
              entry.practice?.due_reason === "mastery_objective") && (
              <span className="rounded-md bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700 dark:text-emerald-300">
                {t("Mastery interval boost")}
              </span>
            )}
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-1">
          <Tooltip label={t("Edit question")}>
            <Link
              href={scopedUrl(
                `/space/questions/${entry.id}/edit?${[mistakesOnly && "view=mistakes", listQuery].filter(Boolean).join("&")}`,
              )}
              prefetch={false}
              aria-label={t("Edit question")}
              aria-disabled={disabled}
              tabIndex={disabled ? -1 : undefined}
              className="rounded-lg p-1.5 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
            >
              <Pencil className="h-3.5 w-3.5" />
            </Link>
          </Tooltip>
          <CategoryMenu
            categories={categories}
            activeIds={filed.map(category => category.id)}
            disabled={disabled}
            onPick={onFile}
            onUnpick={onUnfile}
            onCreate={onCreateAndFile}
          />
          {(onSaveEntryPatch || onSaveQuestionStem) && (
            <Tooltip label={t("Edit question stem")}>
              <button
                type="button"
                onClick={() => setStemEditorOpen(true)}
                disabled={disabled}
                aria-label={t("Edit question stem")}
                className="rounded-lg p-1.5 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)]/60 hover:text-[var(--foreground)] disabled:opacity-40"
              >
                <Pencil className="h-3.5 w-3.5" />
              </button>
            </Tooltip>
          )}
          {onVariantsSaved && (
            <Tooltip label={t("Generate similar questions")}>
              <button
                type="button"
                onClick={() => setVariantsOpen(true)}
                disabled={disabled}
                aria-label={t("Generate similar questions")}
                className={`rounded-lg p-1.5 transition-colors disabled:opacity-40 ${
                  entry.variant_plan
                    ? "text-amber-600 hover:bg-amber-500/10 dark:text-amber-400"
                    : "text-[var(--muted-foreground)] hover:bg-[var(--muted)]/60 hover:text-[var(--foreground)]"
                }`}
              >
                <Lightbulb className="h-3.5 w-3.5" />
              </button>
            </Tooltip>
          )}
          <Tooltip label={entry.bookmarked ? t("Unmark question") : t("Mark question")}>
            <button
              type="button"
              onClick={onToggleBookmark}
              disabled={disabled}
              aria-label={entry.bookmarked ? t("Unmark question") : t("Mark question")}
              className={`rounded-lg p-1.5 transition-colors disabled:opacity-40 ${
                entry.bookmarked
                  ? "text-[var(--primary)]"
                  : "text-[var(--muted-foreground)] hover:bg-[var(--muted)]/60 hover:text-[var(--foreground)]"
              }`}
            >
              <Bookmark className="h-3.5 w-3.5" fill={entry.bookmarked ? "currentColor" : "none"} />
            </button>
          </Tooltip>
          {showReviewState && (
            <Tooltip label={resolveLabel}>
              <button
                type="button"
                onClick={onToggleResolved}
                disabled={disabled || requiresTransfer}
                aria-label={resolveLabel}
                className={`rounded-lg p-1.5 transition-colors disabled:opacity-40 ${
                  entry.resolved
                    ? "text-green-600 dark:text-green-400"
                    : "text-[var(--muted-foreground)] hover:bg-[var(--muted)]/60 hover:text-[var(--foreground)]"
                }`}
              >
                {entry.resolved ? (
                  <RotateCcw className="h-3.5 w-3.5" />
                ) : (
                  <CheckCheck className="h-3.5 w-3.5" />
                )}
              </button>
            </Tooltip>
          )}
          <Tooltip label={t("Delete")}>
            <button
              type="button"
              onClick={onDelete}
              disabled={disabled}
              aria-label={t("Delete")}
              className="rounded-lg p-1.5 text-[var(--muted-foreground)] transition-colors hover:bg-red-50 hover:text-red-500 disabled:opacity-40 dark:hover:bg-red-950/30"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          </Tooltip>
        </div>
      </div>

      <div
        className="mt-3 min-w-0 text-[14px] text-foreground sm:ps-8"
        data-testid="question-stem"
      >
        <MarkdownRenderer
          learningTextSize={16}
          content={practiceMarkdown(entry.question)}
          variant="prose"
          className="text-[14px] leading-relaxed [overflow-wrap:anywhere] [&_pre]:max-w-full [&_pre]:overflow-x-auto"
          allowHtml={false}
        />
      </div>

      {/* Align with the checkbox width and gap above. */}
      <div className="mt-3 space-y-2 ps-8">
        {hasOptions && !originalPdf && (
          <div className="space-y-1">
            {Object.entries(options).map(([key, text]) => {
              const isUserAnswer =
                answersVisible &&
                (multi ? picks.includes(key) : optionIsAnswer(key, text, entry.user_answer || ""));
              const isCorrectAnswer =
                answersVisible &&
                (multi ? answers.includes(key) : optionIsAnswer(key, text, entry.correct_answer || ""));
              const isWrongPick = isUserAnswer && result === "incorrect";
              return (
                <div
                  key={key}
                  className={`flex items-start gap-2.5 rounded-lg border px-3 py-1.5 text-[13px] ${
                    isCorrectAnswer
                      ? "border-green-200 bg-green-50/60 dark:border-green-900 dark:bg-green-950/20"
                      : isWrongPick
                        ? "border-red-200 bg-red-50/60 dark:border-red-900 dark:bg-red-950/20"
                        : "border-transparent bg-[var(--muted)]/30"
                  }`}
                >
                  <span
                    className={`mt-px shrink-0 font-semibold ${
                      isCorrectAnswer
                        ? "text-green-600 dark:text-green-400"
                        : isWrongPick
                          ? "text-red-600 dark:text-red-400"
                          : "text-[var(--muted-foreground)]"
                    }`}
                  >
                    {key}.
                  </span>
                  <div
                    className={`min-w-0 flex-1 [overflow-wrap:anywhere] ${
                      isCorrectAnswer || isWrongPick
                        ? "text-[var(--foreground)]"
                        : "text-[var(--muted-foreground)]"
                    }`}
                  >
                    <MarkdownRenderer
                      learningTextSize={16}
                      content={practiceMarkdown(text)}
                      variant="compact"
                      className="font-sans text-[13px] [&_p:first-child]:mt-0 [&_p:last-child]:mb-0 [&_p]:my-0"
                      allowHtml={false}
                    />
                  </div>
                  {isCorrectAnswer && (
                    <span className="mt-px shrink-0 text-[10px] font-medium text-green-600 dark:text-green-400">
                      ✓ {t("Correct")}
                    </span>
                  )}
                  {isWrongPick && (
                    <span className="mt-px shrink-0 text-[10px] font-medium text-red-600 dark:text-red-400">
                      ✗ {t("Your pick")}
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        )}
        <details
          open={collapse ? undefined : true}
          onToggle={event => setAnswersVisible(event.currentTarget.open)}
          className="space-y-2"
        >
          <summary className="cursor-pointer py-1 text-xs font-medium text-[var(--muted-foreground)] hover:text-[var(--foreground)]">
            {t("Answer and explanation")}
          </summary>

          {(!hasOptions || originalPdf) && (
            <div className="grid gap-2 sm:grid-cols-2">
              <AnswerBlock
                label={`${t("Your Answer")}${
                  result === "correct" ? " ✓" : result === "incorrect" ? " ✗" : ""
                }`}
                body={displayPracticeAnswer(entry.user_answer, entry.parts?.length)}
                tone={
                  result === "correct" ? "correct" : result === "incorrect" ? "wrong" : "neutral"
                }
                isCode={isCode}
              />
              <AnswerBlock
                label={t("Reference Answer")}
                body={entry.correct_answer}
                tone="correct"
                isCode={isCode}
              />
            </div>
          )}

          {hasOptions && !originalPdf && showReviewState && entry.user_answer && (
            <AnswerBlock label={t("Your Answer")} body={displayPracticeAnswer(entry.user_answer, entry.parts?.length)} tone="neutral" isCode={isCode} />
          )}
          <NotebookAnswerImages images={entry.user_answer_images} />
          {entry.ai_judgment && <AnswerBlock label={t("Mistake diagnosis")} body={entry.ai_judgment} tone="neutral" isCode={false} />}
          {entry.explanation && (!originalPdf || answersVisible) && (
            <div className="rounded-lg border border-blue-200/60 bg-blue-50/30 px-3 py-2 dark:border-blue-900/40 dark:bg-blue-950/15">
              <div className="mb-1 text-[10.5px] font-medium uppercase tracking-wide text-blue-600 dark:text-blue-400">
                {t("Explanation")}
              </div>
              <div className="text-[13px] leading-relaxed text-[var(--foreground)]">
                <MarkdownRenderer
                  learningTextSize={16}
                  content={practiceMarkdown(entry.explanation)}
                  variant="prose"
                  className="text-[13px] leading-relaxed"
                  enableMath
                />
              </div>
            </div>
          )}

          {!!entry.practice?.review_count && (
            <AnswerBlock
              label={t("Latest practice answer")}
              body={displayPracticeAnswer(entry.practice.last_answer, entry.parts?.length)}
              tone={entry.practice.last_rating === "again" ? "wrong" : "neutral"}
              isCode={isCode}
            />
          )}
        </details>

        {entry.variant_plan &&
          (entry.variant_plan.analysis ||
            entry.variant_plan.method_table ||
            entry.variant_plan.summary) && (
            <details className="rounded-lg border border-amber-200/60 bg-amber-50/25 px-3 py-2 text-[12.5px] dark:border-amber-900/40 dark:bg-amber-950/15">
              <summary className="cursor-pointer select-none text-xs font-medium text-amber-800 dark:text-amber-300">
                {t("Type summary")}
              </summary>
              <div className="mt-2 space-y-2.5 text-[var(--foreground)]">
                {entry.variant_plan.summary && (
                  <MarkdownRenderer
                    learningTextSize={16}
                    content={practiceMarkdown(entry.variant_plan.summary)}
                    variant="prose"
                    className="text-[12.5px] leading-relaxed [&_p:first-child]:mt-0 [&_p:last-child]:mb-0"
                    allowHtml={false}
                    enableMath
                  />
                )}
                {entry.variant_plan.analysis && (
                  <MarkdownRenderer
                    learningTextSize={16}
                    content={practiceMarkdown(entry.variant_plan.analysis)}
                    variant="prose"
                    className="text-[12.5px] leading-relaxed [&_p:first-child]:mt-0 [&_p:last-child]:mb-0"
                    allowHtml={false}
                    enableMath
                  />
                )}
                {entry.variant_plan.method_table && (
                  <MarkdownRenderer
                    learningTextSize={16}
                    content={practiceMarkdown(entry.variant_plan.method_table)}
                    variant="prose"
                    className="text-[12px] leading-relaxed [&_p:first-child]:mt-0 [&_p:last-child]:mb-0"
                    allowHtml={false}
                    enableMath
                  />
                )}
              </div>
            </details>
          )}
        {entry.variant_children && entry.variant_children.length > 0 && (
          <details className="rounded-lg border border-indigo-200/60 bg-indigo-50/25 px-3 py-2 text-[12px] dark:border-indigo-900/40 dark:bg-indigo-950/15">
            <summary className="flex cursor-pointer select-none flex-wrap items-center justify-between gap-2 text-xs font-medium text-indigo-800 dark:text-indigo-300">
              <span className="inline-flex items-center gap-1.5">
                <GitBranch className="h-3.5 w-3.5" />
                {t("Linked variants ({{mastered}}/{{total}} mastered)", {
                  mastered: entry.variant_children.filter(child => child.mastered).length,
                  total: entry.variant_children.length,
                })}
              </span>
              <span className="flex items-center gap-2">
                {onViewFamily && (
                  <button
                    type="button"
                    onClick={event => {
                      event.preventDefault();
                      onViewFamily(entry.id);
                    }}
                    className="rounded border border-indigo-300/60 px-2 py-0.5 text-[11px] hover:bg-indigo-500/10 dark:border-indigo-800"
                  >
                    {t("Filter family")}
                  </button>
                )}
                {onPracticeVariants && (
                  <button
                    type="button"
                    onClick={event => {
                      event.preventDefault();
                      onPracticeVariants(entry.variant_children!.map(child => child.id));
                    }}
                    className="inline-flex items-center gap-1 rounded bg-indigo-600 px-2 py-0.5 text-[11px] font-medium text-white hover:bg-indigo-700"
                  >
                    <Play className="h-2.5 w-2.5" />
                    {t("Practice variants")}
                  </button>
                )}
              </span>
            </summary>
            <ul className="mt-2 space-y-1.5 border-t border-indigo-200/50 pt-2 dark:border-indigo-900/40">
              {entry.variant_children.map(child => (
                <li
                  key={child.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-background/70 px-2.5 py-1.5"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="rounded bg-indigo-500/10 px-1.5 py-0.5 text-[10px] font-medium text-indigo-700 dark:text-indigo-300">
                        {t(VARIANT_TIER_LABELS[child.variant_tier] || child.variant_tier || "Variant")}
                      </span>
                      {child.difficulty && (
                        <span className="text-[10px] uppercase text-[var(--muted-foreground)]">
                          {child.difficulty}
                        </span>
                      )}
                      <span
                        className={`text-[10px] font-medium ${
                          child.mastered
                            ? "text-emerald-600 dark:text-emerald-400"
                            : "text-amber-600 dark:text-amber-400"
                        }`}
                      >
                        {child.mastered ? `✓ ${t("Mastered")}` : t("Pending practice")}
                      </span>
                    </div>
                    <p className="mt-0.5 truncate text-xs text-[var(--foreground)]">
                      {child.question_preview}
                    </p>
                  </div>
                  {onPracticeVariants && (
                    <button
                      type="button"
                      onClick={() => onPracticeVariants([child.id])}
                      className="shrink-0 rounded border border-[var(--border)] px-2 py-1 text-[11px] font-medium hover:bg-[var(--muted)]"
                    >
                      {t("Practice")}
                    </button>
                  )}
                </li>
              ))}
            </ul>
          </details>
        )}

        <div className="flex flex-wrap items-center gap-2">
          {textbook?.subject.kb_ref && (
            <Link
              href={scopedUrl(`/chat?${new URLSearchParams({ capability: "deep_solve", kb: textbook.subject.kb_ref })}`)}
              className="inline-flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-xs font-medium text-primary hover:bg-muted"
              onClick={() => {
                const choices = Object.entries(options).map(([key, value]) => `${key}. ${value}`);
                setPendingPrompt(
                  [
                    t(
                      "Solve this problem using the textbook section {{section}}. Retrieve and cite the relevant definitions, formulas or examples first. If the problem relies on a missing diagram or a condition is missing, ask me to supply it.",
                      { section: `${t(textbook.subject.title)} · ${textbook.label}` },
                    ),
                    entry.question,
                    ...choices,
                  ].join("\n\n"),
                );
              }}
            >
              <BookOpen size={13} />
              {t("Solve with textbook")}
            </Link>
          )}
          <button
            type="button"
            onClick={() => setLessonOpen(true)}
            disabled={disabled}
            className="inline-flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-xs font-medium text-primary hover:bg-muted disabled:opacity-50"
          >
            <Sparkles size={13} />
            {t("AI illustrated solution")}
          </button>
          {onFindSimilar && (
            <button
              type="button"
              onClick={() => onFindSimilar(entry.id)}
              disabled={disabled}
              className="inline-flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-xs font-medium text-foreground hover:bg-muted disabled:opacity-50"
            >
              <Search size={13} />
              {t("Find similar in bank")}
            </button>
          )}
        </div>
        {lessonOpen && (
          <QuestionLessonDialog entryId={entry.id} onClose={() => setLessonOpen(false)} />
        )}
        <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5 text-[11px]">
          <div className="flex flex-wrap items-center gap-1.5">
            {filed
              .filter(category => !textbook || !category.name.startsWith("教材·"))
              .map(category => (
                <span
                  key={category.id}
                  className="inline-flex items-center gap-1 rounded-md border border-[var(--border)] bg-[var(--muted)]/40 py-0.5 pl-2 pr-1 text-[var(--muted-foreground)]"
                >
                  {category.name}
                  <Tooltip label={t("Remove tag")}>
                    <button
                      type="button"
                      onClick={() => void onUnfile(category.id)}
                      disabled={disabled}
                      aria-label={t("Remove tag")}
                      className="rounded p-0.5 transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)] disabled:opacity-40"
                    >
                      <X className="h-2.5 w-2.5" />
                    </button>
                  </Tooltip>
                </span>
              ))}
            {hasConversationSession && entry.source !== "import" && (
              <Link
                href={
                  entry.source === "mastery_path" && (entry.mastery_path_id || entry.material_id)
                    ? masterySessionRoute(
                        entry.mastery_path_id || entry.material_id,
                        entry.session_id,
                      )
                    : `/chat/${encodeURIComponent(entry.session_id)}`
                }
                className="inline-flex items-center gap-1.5 rounded-md border border-[var(--border)] bg-[var(--muted)]/40 px-2 py-0.5 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
              >
                <ExternalLink size={10} />
                {entry.session_title || t("Original Session")}
              </Link>
            )}
            {entry.mastery_path_id && entry.source !== "mastery_path" && (
              <Link
                href={masteryTopicRoute(entry.mastery_path_id)}
                className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-emerald-700 transition-colors hover:bg-emerald-500/15 dark:text-emerald-300"
              >
                <ExternalLink size={10} />
                {t("Mastery Path")}
              </Link>
            )}
            {independentProvenance && (
              <span className="inline-flex items-center rounded-md border border-[var(--border)] bg-[var(--muted)]/40 px-2 py-0.5 text-[var(--muted-foreground)]">
                {independentProvenance}
              </span>
            )}
            {entry.pdf_sources?.map(source => (
              <a
                key={`${source.document_id}:${source.page}:${source.number}`}
                href={questionImportSourceUrl(source)}
                target="_blank"
                rel="noreferrer"
                className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-border px-2 py-0.5 text-primary hover:bg-muted"
              >
                <ExternalLink size={10} className="shrink-0" />
                <span className="max-w-[15rem] truncate">{source.filename}</span>
                {t(source.source_kind === "photo" ? "Photo {{page}}" : "PDF p. {{page}}", { page: source.page })}
                {source.number && ` · ${t("No. {{number}}", { number: source.number })}`}
              </a>
            ))}
            {entry.source === "book" && entry.material_id && (
              <Link
                href={bookRoute(entry.material_id, entry.section_id)}
                className="inline-flex items-center gap-1.5 rounded-md border border-[var(--border)] bg-[var(--muted)]/40 px-2 py-0.5 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
              >
                <ExternalLink size={10} />
                {entry.section_title || entry.material_title || t("Material")}
              </Link>
            )}
            {entry.source === "mastery_path" && entry.material_title && (
              <span className="inline-flex items-center rounded-md border border-[var(--border)] bg-[var(--muted)]/40 px-2 py-0.5 text-[var(--muted-foreground)]">
                {entry.material_title}
                {entry.section_title ? ` · ${entry.section_title}` : ""}
              </span>
            )}
            {entry.source === "immersive_reading" &&
              (entry.material_title || entry.section_title || entry.material_id) && (
                <span className="inline-flex items-center rounded-md border border-[var(--border)] bg-[var(--muted)]/40 px-2 py-0.5 text-[var(--muted-foreground)]">
                  {entry.section_title || entry.material_title || entry.material_id}
                </span>
              )}
            {entry.followup_session_id && (
              <Link
                href={`/chat/${encodeURIComponent(entry.followup_session_id)}`}
                className="inline-flex items-center gap-1.5 rounded-md border border-[var(--border)] bg-[var(--muted)]/40 px-2 py-0.5 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
              >
                <MessageSquare size={10} />
                {t("Follow-up")}
              </Link>
            )}
          </div>
          {!!entry.practice?.is_mistake && !entry.resolved && (
            <span className="text-[var(--muted-foreground)]">
              {t("Next review: {{date}}", {
                date: new Date(entry.practice.due_at * 1000).toLocaleDateString(),
              })}
            </span>
          )}
          <span className="text-[var(--muted-foreground)]">
            {new Date(entry.created_at * 1000).toLocaleString()}
          </span>
        </div>
      </div>

      {stemEditorOpen && (onSaveEntryPatch || onSaveQuestionStem) && (
        <QuestionEntryEditor
          question={entry.question}
          entry={entry}
          onClose={() => setStemEditorOpen(false)}
          onSave={onSaveQuestionStem}
          onSavePatch={onSaveEntryPatch}
        />
      )}

      {variantsOpen && onVariantsSaved && (
        <QuestionVariantsDialog
          entry={entry}
          onClose={() => setVariantsOpen(false)}
          onGenerated={() => onVariantsSaved([])}
          onSaved={ids => {
            onVariantsSaved(ids);
          }}
          onSaveAndPractice={onPracticeVariants}
        />
      )}
    </li>
  );
}
