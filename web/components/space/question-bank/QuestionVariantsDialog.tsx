"use client";

import { useEffect, useState } from "react";
import { Lightbulb, Loader2, Printer } from "lucide-react";
import { useTranslation } from "react-i18next";
import MarkdownRenderer from "@/components/common/MarkdownRenderer";
import Modal from "@/components/common/Modal";
import Button from "@/components/ui/Button";
import { notify } from "@/lib/notifications";
import {
  generateQuestionVariants,
  getSavedQuestionVariants,
  saveQuestionVariants,
  type NotebookEntry,
  type QuestionVariant,
} from "@/lib/notebook-api";
import { optionIsAnswer } from "@/lib/question-bank-answers";
import { practiceMarkdown } from "@/lib/practice-content";
import QuestionPrintPreview, {
  type PrintableQuestionEntry,
  type QuestionPrintMode,
} from "./QuestionPrintPreview";

const VARIANT_TYPE_LABELS: Record<string, string> = {
  single_choice: "Single Choice",
  multi_choice: "Multiple Select",
  true_false: "True or False",
  fill_blank: "Fill in the Blank",
  short_answer: "Short Answer",
};

const ERRORS: Record<string, string> = {
  variants_invalid: "The model did not return usable variants. Try again.",
  variants_reasoning_exhausted:
    "This question used up the model's reasoning budget, so no verifiable variants were produced. Add a reference answer or use a more standard question.",
  variants_need_text:
    "This question has no readable text to generate variants from. Edit the stem first.",
  variants_model_unconfigured:
    "Choose a language model in Settings to generate variants.",
  variants_model_failed:
    "The configured model could not generate variants. Check the model in Settings or try again.",
  variants_timed_out: "The model took too long to generate variants. Try again.",
};

/** Default and selectable variant counts. The API accepts 1–5. */
const DEFAULT_VARIANT_COUNT = 3;
const VARIANT_COUNT_OPTIONS = [1, 2, 3, 5] as const;

function errorText(reason: unknown, t: (key: string) => string): string {
  const code = reason instanceof Error ? reason.message : String(reason);
  return ERRORS[code] ? t(ERRORS[code]) : code;
}

/**
 * «举一反三»: ask the model for same-skill variants of this question, let the
 * learner drop the weak ones, then file the rest into the bank.
 *
 * Generation and saving are one dialog because the variant is only useful if
 * the learner can see the wording and the solution before keeping it.
 */
export default function QuestionVariantsDialog({
  entry,
  onClose,
  onSaved,
  onSaveAndPractice,
  onGenerated,
}: {
  entry: NotebookEntry;
  onClose: () => void;
  onSaved: (ids: number[]) => void;
  onSaveAndPractice?: (ids: number[]) => void;
  onGenerated?: () => void;
}) {
  const { t, i18n } = useTranslation();
  const [count, setCount] = useState<number>(DEFAULT_VARIANT_COUNT);
  const [variants, setVariants] = useState<QuestionVariant[] | null>(null);
  const [summary, setSummary] = useState(entry.variant_plan?.summary ?? "");
  const [analysis, setAnalysis] = useState(entry.variant_plan?.analysis ?? "");
  const [methodTable, setMethodTable] = useState(entry.variant_plan?.method_table ?? "");
  const [selected, setSelected] = useState<ReadonlySet<number>>(new Set());
  const [phase, setPhase] = useState<"idle" | "loading" | "generating" | "saving">("idle");
  const [error, setError] = useState("");
  const [printMode, setPrintMode] = useState<QuestionPrintMode | null>(null);
  const busy = phase === "generating" || phase === "saving";
  const language = (i18n.resolvedLanguage ?? i18n.language ?? "").startsWith("zh")
    ? "zh"
    : "en";

  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        const saved = await getSavedQuestionVariants(entry.id);
        if (!active || !saved) return;
        const savedVariants = Array.isArray(saved.variants) ? saved.variants : [];
        const hasPlan =
          saved.cached ||
          savedVariants.length > 0 ||
          Boolean(saved.summary || saved.analysis || saved.method_table);
        if (!hasPlan) return;
        if (saved.summary) setSummary(saved.summary);
        if (saved.analysis) setAnalysis(saved.analysis);
        if (saved.method_table) setMethodTable(saved.method_table);
        if (savedVariants.length > 0) {
          setVariants(savedVariants);
          setSelected(new Set(savedVariants.map((_, index) => index)));
        }
      } catch {
        // Ignore initial cache lookup failures; manual generation remains available.
      }
    })();
    return () => {
      active = false;
    };
  }, [entry.id]);
  const selectedVariants = variants?.filter((_, index) => selected.has(index)) ?? [];
  const hasStudyGuide = Boolean(summary.trim() || analysis.trim() || methodTable.trim());
  const printableEntries: PrintableQuestionEntry[] = selectedVariants.map(
    (variant, index) => ({
      id: index,
      question: variant.question,
      options: variant.options,
      question_type: variant.question_type,
      correct_answer: variant.correct_answer,
      explanation: variant.explanation,
      difficulty: variant.difficulty,
      focus: variant.focus,
      type_summary: variant.type_summary,
      variation: variant.variation,
    }),
  );

  async function generate() {
    setPhase("generating");
    setError("");
    try {
      const result = await generateQuestionVariants(entry.id, count, language);
      if (result.variants.length === 0) {
        setError(t("The model did not return usable variants. Try again."));
        return;
      }
      setSummary(result.summary);
      setAnalysis(result.analysis);
      setMethodTable(result.method_table);
      setVariants(result.variants);
      setSelected(new Set(result.variants.map((_, index) => index)));
      onGenerated?.();
    } catch (reason) {
      setError(errorText(reason, t));
    } finally {
      setPhase("idle");
    }
  }

  async function save(startPractice = false) {
    if (!variants) return;
    const picked = variants.filter((_, index) => selected.has(index));
    if (picked.length === 0) return;
    setPhase("saving");
    setError("");
    try {
      const result = await saveQuestionVariants(entry.id, picked);
      notify(t("Questions added to the question bank."), { tone: "success" });
      onSaved(result.ids);
      if (startPractice && onSaveAndPractice && result.ids.length > 0) {
        onSaveAndPractice(result.ids);
      }
      onClose();
    } catch (reason) {
      setError(errorText(reason, t));
    } finally {
      setPhase("idle");
    }
  }

  function toggle(index: number) {
    setSelected(previous => {
      const next = new Set(previous);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });
  }

  if (printMode) {
    return (
      <QuestionPrintPreview
        entries={printableEntries}
        initialMode={printMode}
        showAnswerToggle={false}
        studyGuide={{
          sourceQuestion: entry.question,
          summary,
          analysis,
          methodTable,
        }}
        onClose={() => setPrintMode(null)}
      />
    );
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={t("Generate similar questions")}
      titleIcon={<Lightbulb className="h-[18px] w-[18px]" />}
      width="xl"
      closeOnBackdrop={!busy}
      closeOnEscape={!busy}
      showCloseButton={!busy}
      footer={
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-[11px] tabular-nums text-[var(--muted-foreground)]">
            {variants ? `${selected.size} / ${variants.length}` : ""}
          </span>
          <div className="flex items-center gap-2">
            <Button variant="ghost" size="sm" onClick={onClose} disabled={busy}>
              {t("Cancel")}
            </Button>
            {variants ? (
              <>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => void generate()}
                  disabled={busy}
                >
                  {t("Generate again")}
                </Button>
                <Button
                  variant={onSaveAndPractice ? "secondary" : "primary"}
                  size="sm"
                  onClick={() => void save(false)}
                  disabled={busy || selected.size === 0}
                  loading={phase === "saving"}
                >
                  {t("Add to question bank")}
                </Button>
                {onSaveAndPractice && (
                  <Button
                    variant="primary"
                    size="sm"
                    onClick={() => void save(true)}
                    disabled={busy || selected.size === 0}
                    loading={phase === "saving"}
                  >
                    {t("Save & practice now")}
                  </Button>
                )}
              </>
            ) : (
              <Button
                variant="primary"
                size="sm"
                onClick={() => void generate()}
                loading={phase === "generating"}
              >
                {t("Generate")}
              </Button>
            )}
          </div>
        </div>
      }
    >
      <div className="space-y-4 px-5 py-5">
        <div className="rounded-xl border border-[var(--border)] bg-[var(--muted)]/20 px-3 py-2.5">
          <p className="mb-1 text-[10.5px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
            {t("Question")}
          </p>
          <MarkdownRenderer
            learningTextSize={16}
            content={practiceMarkdown(entry.question)}
            variant="prose"
            className="text-[13.5px] leading-relaxed [overflow-wrap:anywhere]"
            allowHtml={false}
            enableMath
          />
        </div>

        {analysis && (
          <div className="rounded-xl border border-[var(--border)] bg-[var(--muted)]/20 px-3 py-2.5">
            <MarkdownRenderer
              learningTextSize={16}
              content={practiceMarkdown(analysis)}
              variant="prose"
              className="text-[12.5px] leading-relaxed [&_p:first-child]:mt-0 [&_p:last-child]:mb-0"
              allowHtml={false}
              enableMath
            />
          </div>
        )}

        {summary && (
          <div className="rounded-xl border border-[var(--primary)]/25 bg-[var(--primary)]/5 px-3 py-2.5">
            <p className="mb-1 text-[10.5px] font-medium uppercase tracking-wide text-[var(--primary)]">
              {t("Type summary")}
            </p>
            <MarkdownRenderer
              learningTextSize={16}
              content={practiceMarkdown(summary)}
              variant="prose"
              className="text-[12.5px] leading-relaxed [&_p:first-child]:mt-0 [&_p:last-child]:mb-0"
              allowHtml={false}
              enableMath
            />
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2">
          {!variants ? (
            <p className="text-[12px] leading-relaxed text-[var(--muted-foreground)]">
              {t(
                "AI writes new questions that train the same skill, with a worked solution for each.",
              )}
            </p>
          ) : (
            <span />
          )}
          <div
            className="inline-flex items-center gap-1.5 text-[11.5px] text-[var(--muted-foreground)]"
            role="group"
            aria-label={t("Count")}
          >
            <span>{t("Count")}:</span>
            {VARIANT_COUNT_OPTIONS.map(option => (
              <button
                key={option}
                type="button"
                disabled={busy}
                aria-pressed={count === option}
                onClick={() => setCount(option)}
                className={`rounded-md px-2 py-0.5 text-[11.5px] font-medium tabular-nums transition-colors ${
                  count === option
                    ? "bg-[var(--primary)] text-[var(--primary-foreground)]"
                    : "bg-[var(--muted)] text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
                } disabled:cursor-not-allowed disabled:opacity-50`}
              >
                {option}
              </button>
            ))}
          </div>
        </div>

        {error && (
          <p role="alert" className="rounded-lg bg-[var(--muted)] px-3 py-2 text-sm text-destructive">
            {error}
          </p>
        )}

        {phase === "generating" && (
          <p role="status" className="flex items-center gap-2 text-sm text-[var(--muted-foreground)]">
            <Loader2 size={15} className="animate-spin" /> {t("Generating…")}
          </p>
        )}

        {variants && (
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="secondary"
              size="sm"
              icon={<Printer size={14} />}
              onClick={() => setPrintMode("worksheet")}
              disabled={busy || selected.size === 0}
            >
              {t("Print questions")}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              icon={<Printer size={14} />}
              onClick={() => setPrintMode("solutions")}
              disabled={busy || selected.size === 0}
            >
              {t("Print solutions")}
            </Button>
            {hasStudyGuide && (
              <Button
                variant="secondary"
                size="sm"
                icon={<Printer size={14} />}
                onClick={() => setPrintMode("summary")}
                disabled={busy}
              >
                {t("Print summary")}
              </Button>
            )}
          </div>
        )}

        {variants && (
          <ul className="space-y-2.5">
            {variants.map((variant, index) => (
              <li
                key={`${index}-${variant.question.slice(0, 24)}`}
                className="rounded-xl border border-[var(--border)] bg-[var(--card)] px-3 py-3"
              >
                <div className="flex items-start gap-2.5">
                  <input
                    type="checkbox"
                    checked={selected.has(index)}
                    onChange={() => toggle(index)}
                    disabled={busy}
                    aria-label={`${t("Select")} ${index + 1}`}
                    className="mt-1 h-3.5 w-3.5 shrink-0 cursor-pointer accent-[var(--primary)]"
                  />
                  <div className="min-w-0 flex-1 space-y-2">
                    <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                      {variant.question_type && (
                        <span className="rounded-md bg-[var(--muted)] px-1.5 py-0.5 font-medium text-[var(--muted-foreground)]">
                          {t(
                            VARIANT_TYPE_LABELS[variant.question_type] ||
                              variant.question_type,
                          )}
                        </span>
                      )}
                      {variant.difficulty && (
                        <span className="rounded-md bg-amber-500/10 px-1.5 py-0.5 text-amber-800 dark:text-amber-300">
                          {variant.difficulty}
                        </span>
                      )}
                      {variant.focus && (
                        <span className="rounded-md bg-[var(--primary)]/10 px-1.5 py-0.5 text-[var(--primary)]">
                          {variant.focus}
                        </span>
                      )}
                    </div>
                    {variant.type_summary && (
                      <p className="text-[12px] font-medium leading-relaxed text-[var(--foreground)]">
                        {variant.type_summary}
                      </p>
                    )}
                    {variant.variation && (
                      <p className="text-[11px] leading-relaxed text-[var(--muted-foreground)]">
                        {t("Variation")}: {variant.variation}
                      </p>
                    )}
                    <div className="text-[13.5px] leading-relaxed" data-testid="variant-stem">
                      <MarkdownRenderer
                        learningTextSize={16}
                        content={practiceMarkdown(variant.question)}
                        variant="prose"
                        className="text-[13.5px] leading-relaxed [overflow-wrap:anywhere]"
                        allowHtml={false}
                        enableMath
                      />
                    </div>
                    {Object.keys(variant.options).length > 0 && (
                      <div className="space-y-1">
                        {Object.entries(variant.options)
                          .sort(([a], [b]) => a.localeCompare(b))
                          .map(([key, text]) => {
                            const correct = optionIsAnswer(key, text, variant.correct_answer);
                            return (
                              <div
                                key={key}
                                className={`flex items-start gap-2 rounded-lg border px-2.5 py-1.5 text-[12.5px] ${
                                  correct
                                    ? "border-green-200 bg-green-50/60 dark:border-green-900 dark:bg-green-950/20"
                                    : "border-transparent bg-[var(--muted)]/30"
                                }`}
                              >
                                <span
                                  className={`mt-px shrink-0 font-semibold ${
                                    correct
                                      ? "text-green-600 dark:text-green-400"
                                      : "text-[var(--muted-foreground)]"
                                  }`}
                                >
                                  {key}.
                                </span>
                                <div className="min-w-0 flex-1 [overflow-wrap:anywhere]">
                                  <MarkdownRenderer
                                    learningTextSize={16}
                                    content={practiceMarkdown(text)}
                                    variant="compact"
                                    className="font-sans text-[12.5px] [&_p:first-child]:mt-0 [&_p:last-child]:mb-0 [&_p]:my-0"
                                    allowHtml={false}
                                    enableMath
                                  />
                                </div>
                              </div>
                            );
                          })}
                      </div>
                    )}
                    <details className="text-[12px] text-[var(--muted-foreground)]">
                      <summary className="cursor-pointer py-0.5 text-xs font-medium hover:text-[var(--foreground)]">
                        {t("Answer and explanation")}
                      </summary>
                      <div className="mt-1.5 space-y-1.5">
                        {variant.correct_answer && (
                          <div className="flex flex-wrap items-baseline gap-1 text-[var(--foreground)]">
                            <span className="shrink-0 font-medium">{t("Reference Answer")}:</span>
                            <MarkdownRenderer
                              learningTextSize={16}
                              content={practiceMarkdown(variant.correct_answer)}
                              variant="compact"
                              className="text-[12.5px] [&_p:first-child]:mt-0 [&_p:last-child]:mb-0 [&_p]:my-0"
                              allowHtml={false}
                              enableMath
                            />
                          </div>
                        )}
                        {variant.explanation && (
                          <div className="text-[12.5px] leading-relaxed text-[var(--foreground)]">
                            <MarkdownRenderer
                              learningTextSize={16}
                              content={practiceMarkdown(variant.explanation)}
                              variant="prose"
                              className="text-[12.5px] leading-relaxed"
                              allowHtml={false}
                              enableMath
                            />
                          </div>
                        )}
                      </div>
                    </details>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        )}

        {methodTable && (
          <div className="rounded-xl border border-[var(--border)] bg-[var(--muted)]/20 px-3 py-2.5">
            <MarkdownRenderer
              learningTextSize={16}
              content={practiceMarkdown(methodTable)}
              variant="prose"
              className="text-[12px] leading-relaxed [&_p:first-child]:mt-0 [&_p:last-child]:mb-0"
              allowHtml={false}
              enableMath
            />
          </div>
        )}
      </div>
    </Modal>
  );
}
