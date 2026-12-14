"use client";

import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import ReactMarkdown from "react-markdown";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import { Download, Printer } from "lucide-react";
import { useTranslation } from "react-i18next";
import "katex/dist/katex.min.css";
import { hasMarkdownMath, processMarkdownContent } from "@/lib/latex";
import { markdownUrlTransform, normalizeMarkdownForDisplay } from "@/lib/markdown-display";
import { downloadQuestions, type QuestionExportFormat } from "@/lib/practice-api";
import type { NotebookEntry } from "@/lib/notebook-api";
import { hasOriginalPdfQuestion, practiceMarkdown } from "@/lib/practice-content";
import { rehypeDirAuto } from "@/lib/rehype-dir-auto";
import { Dialog } from "@/shared/ui/Dialog";
import styles from "./QuestionPrintPreview.module.css";

export type PrintableQuestionEntry = Pick<NotebookEntry, "id" | "question" | "options"> &
  Partial<
    Pick<
      NotebookEntry,
      "question_type" | "correct_answer" | "explanation" | "difficulty" | "variant_plan"
    >
  > & {
    focus?: string;
    type_summary?: string;
    variation?: string;
    points?: number;
  };

export interface PrintableStudyGuide {
  sourceQuestion?: string;
  summary?: string;
  analysis?: string;
  methodTable?: string;
}

/** Which printable sheet to show. */
export type QuestionPrintMode = "worksheet" | "solutions" | "summary";

function PrintMarkdown({ content }: { content: string }) {
  const normalized = normalizeMarkdownForDisplay(practiceMarkdown(content));
  const hasMath = hasMarkdownMath(normalized);
  return (
    <ReactMarkdown
      skipHtml
      remarkPlugins={hasMath ? [remarkGfm, remarkMath] : [remarkGfm]}
      rehypePlugins={hasMath ? [rehypeKatex, rehypeDirAuto] : [rehypeDirAuto]}
      urlTransform={markdownUrlTransform}
    >
      {hasMath ? processMarkdownContent(normalized) : normalized}
    </ReactMarkdown>
  );
}

function StudyGuideSection({
  summary,
  analysis,
  methodTable,
  sourceQuestion,
  showSourceQuestion = false,
  t,
}: {
  summary?: string;
  analysis?: string;
  methodTable?: string;
  sourceQuestion?: string;
  showSourceQuestion?: boolean;
  t: (key: string) => string;
}) {
  const cleanSummary = summary?.trim() ?? "";
  const cleanAnalysis = analysis?.trim() ?? "";
  const cleanTable = methodTable?.trim() ?? "";
  const cleanSource = showSourceQuestion ? (sourceQuestion?.trim() ?? "") : "";
  if (!cleanSummary && !cleanAnalysis && !cleanTable && !cleanSource) {
    return null;
  }
  return (
    <section className={styles.studyGuide} aria-label={t("Type summary")}>
      {cleanSource && (
        <div className={styles.guideBlock}>
          <p className={styles.guideHeading}>{t("Question")}</p>
          <PrintMarkdown content={cleanSource} />
        </div>
      )}
      {cleanSummary && (
        <div className={styles.guideBlock}>
          <p className={styles.guideHeading}>{t("Type summary")}</p>
          <PrintMarkdown content={cleanSummary} />
        </div>
      )}
      {cleanAnalysis && (
        <div className={styles.guideBlock}>
          <PrintMarkdown content={cleanAnalysis} />
        </div>
      )}
      {cleanTable && (
        <div className={styles.guideBlock}>
          <PrintMarkdown content={cleanTable} />
        </div>
      )}
    </section>
  );
}

function EntryPositioningMeta({
  entry,
  t,
}: {
  entry: PrintableQuestionEntry;
  t: (key: string) => string;
}) {
  const focus = entry.focus?.trim() ?? "";
  const typeSummary = entry.type_summary?.trim() ?? "";
  const variation = entry.variation?.trim() ?? "";
  const difficulty = entry.difficulty?.trim() ?? "";
  if (!focus && !typeSummary && !variation) return null;
  return (
    <div className={styles.itemMeta}>
      {(focus || difficulty) && (
        <div className={styles.metaBadges}>
          {focus && <span>[{focus}]</span>}
          {difficulty && <span>({difficulty})</span>}
        </div>
      )}
      {typeSummary && <PrintMarkdown content={typeSummary} />}
      {variation && (
        <p>
          <strong>{t("Variation")}:</strong> {variation}
        </p>
      )}
    </div>
  );
}

export default function QuestionPrintPreview({
  entries,
  onClose,
  worksheetTitle,
  durationMinutes,
  initialMode = "worksheet",
  showAnswerToggle = true,
  studyGuide,
}: {
  entries: readonly PrintableQuestionEntry[];
  onClose: () => void;
  worksheetTitle?: string;
  durationMinutes?: number | null;
  /** Open straight on one sheet; the footer still lets the learner switch. */
  initialMode?: QuestionPrintMode;
  /** Hide the "include answers" checkbox when the sheets are printed separately. */
  showAnswerToggle?: boolean;
  /** Optional mother-question positioning, deconstruction, and SOP table. */
  studyGuide?: PrintableStudyGuide;
}) {
  const { t, i18n } = useTranslation();
  const [format, setFormat] = useState<QuestionExportFormat>("word");
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");
  async function download() {
    setExporting(true);
    setExportError("");
    try {
      await downloadQuestions(format, entries, worksheetTitle ?? "", i18n.language.startsWith("zh") ? "zh" : "en");
    } catch (error) {
      setExportError(error instanceof Error ? error.message : t("Export failed."));
    } finally {
      setExporting(false);
    }
  }
  const answerHeadingId = useId();
  const sheet = useRef<HTMLElement>(null);
  const [mode, setMode] = useState<QuestionPrintMode>(initialMode);
  const [includeAnswers, setIncludeAnswers] = useState(false);
  const [includeSummaryOnWorksheet, setIncludeSummaryOnWorksheet] = useState(false);
  const [includeSummaryOnSolutions, setIncludeSummaryOnSolutions] = useState(true);

  const worksheet = mode === "worksheet";
  const solutionsMode = mode === "solutions";
  const summaryOnly = mode === "summary";

  const hasTopGuide = Boolean(
    studyGuide?.summary?.trim() ||
      studyGuide?.analysis?.trim() ||
      studyGuide?.methodTable?.trim(),
  );
  const hasEntryGuide = entries.some(entry =>
    Boolean(
      entry.variant_plan?.summary?.trim() ||
        entry.variant_plan?.analysis?.trim() ||
        entry.variant_plan?.method_table?.trim() ||
        entry.focus?.trim() ||
        entry.type_summary?.trim() ||
        entry.variation?.trim(),
    ),
  );
  const hasAnyGuide = hasTopGuide || hasEntryGuide;

  const hasAnyAnswers = entries.some(entry =>
    Boolean(entry.correct_answer?.trim() || entry.explanation?.trim()),
  );
  const showAnswers = solutionsMode || (worksheet && includeAnswers && hasAnyAnswers);
  const showSummary =
    summaryOnly ||
    (hasAnyGuide &&
      ((worksheet && includeSummaryOnWorksheet) ||
        (solutionsMode && includeSummaryOnSolutions)));

  const sheetKey = `${entries.map(entry => entry.id).join(",")}:${mode}:${
    showAnswers ? "answers" : "sheet"
  }:${showSummary ? "guide" : "plain"}`;
  const [assetState, setAssetState] = useState<{
    key: string;
    status: "ready" | "incomplete";
  } | null>(null);
  const assets = assetState?.key === sheetKey ? assetState.status : "loading";

  useEffect(() => {
    const images = Array.from(sheet.current?.querySelectorAll("img") ?? []);
    const controller = new AbortController();
    const fontReadyPromise = typeof document !== "undefined" ? document.fonts?.ready : undefined;
    let fontsReady = !fontReadyPromise;
    const timeout = window.setTimeout(
      () => setAssetState({ key: sheetKey, status: "incomplete" }),
      15_000,
    );

    const checkReady = () => {
      if (controller.signal.aborted || !fontsReady || images.some(image => !image.complete)) {
        return;
      }
      window.clearTimeout(timeout);
      setAssetState({
        key: sheetKey,
        status: images.some(image => image.naturalWidth === 0) ? "incomplete" : "ready",
      });
    };

    for (const image of images) {
      image.addEventListener("load", checkReady, { signal: controller.signal });
      image.addEventListener("error", checkReady, { signal: controller.signal });
    }
    if (fontReadyPromise) {
      void Promise.resolve(fontReadyPromise).then(
        () => {
          fontsReady = true;
          checkReady();
        },
        () => {
          if (!controller.signal.aborted) {
            window.clearTimeout(timeout);
            setAssetState({ key: sheetKey, status: "incomplete" });
          }
        },
      );
    } else {
      checkReady();
    }

    return () => {
      controller.abort();
      window.clearTimeout(timeout);
    };
  }, [sheetKey]);

  if (typeof document === "undefined") return null;

  const dialogTitle = worksheet
    ? t("Print selected questions")
    : summaryOnly
      ? t("Print summary")
      : t("Print solutions");

  const sheetTitle = worksheet
    ? t("Practice worksheet")
    : summaryOnly
      ? t("Type summary")
      : t("Answer and explanation");

  return createPortal(
    <div className={styles.host}>
      <Dialog
        open
        title={dialogTitle}
        size="xl"
        className={styles.dialog}
        closeLabel={t("Close")}
        onClose={onClose}
        footer={
          <>
            <div className="mr-auto flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
              <div className="inline-flex overflow-hidden rounded-lg border border-border">
                <button
                  type="button"
                  aria-pressed={worksheet}
                  onClick={() => setMode("worksheet")}
                  className={`px-2.5 py-1 text-xs font-medium ${
                    worksheet
                      ? "bg-primary text-primary-foreground"
                      : "text-muted-foreground hover:bg-muted"
                  }`}
                >
                  {t("Questions")}
                </button>
                <button
                  type="button"
                  aria-pressed={solutionsMode}
                  onClick={() => setMode("solutions")}
                  className={`px-2.5 py-1 text-xs font-medium ${
                    solutionsMode
                      ? "bg-primary text-primary-foreground"
                      : "text-muted-foreground hover:bg-muted"
                  }`}
                >
                  {t("Solutions")}
                </button>
                {hasAnyGuide && (
                  <button
                    type="button"
                    aria-pressed={summaryOnly}
                    onClick={() => setMode("summary")}
                    className={`px-2.5 py-1 text-xs font-medium ${
                      summaryOnly
                        ? "bg-primary text-primary-foreground"
                        : "text-muted-foreground hover:bg-muted"
                    }`}
                  >
                    {t("Type summary")}
                  </button>
                )}
              </div>
              {worksheet && showAnswerToggle && hasAnyAnswers && (
                <label className="inline-flex cursor-pointer select-none items-center gap-2 text-xs text-foreground">
                  <input
                    type="checkbox"
                    checked={includeAnswers}
                    onChange={event => setIncludeAnswers(event.target.checked)}
                    className="h-3.5 w-3.5 rounded accent-[var(--primary)]"
                  />
                  {t("Include answers and explanations")}
                </label>
              )}
              {!summaryOnly && hasAnyGuide && (
                <label className="inline-flex cursor-pointer select-none items-center gap-2 text-xs text-foreground">
                  <input
                    type="checkbox"
                    checked={worksheet ? includeSummaryOnWorksheet : includeSummaryOnSolutions}
                    onChange={event =>
                      worksheet
                        ? setIncludeSummaryOnWorksheet(event.target.checked)
                        : setIncludeSummaryOnSolutions(event.target.checked)
                    }
                    className="h-3.5 w-3.5 rounded accent-[var(--primary)]"
                  />
                  {t("Include summary and positioning")}
                </label>
              )}
              {!studyGuide && !summaryOnly && entries.length > 0 && entries.every(e => e.id > 0) && (
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <select
                    aria-label={t("Export format")}
                    className="rounded-lg border border-border bg-background p-2"
                    value={format}
                    disabled={exporting}
                    onChange={e => setFormat(e.target.value as QuestionExportFormat)}
                  >
                    <option value="word">{t("Word")} · {t("Questions")} + {t("Solutions")}</option>
                    <option value="latex">{t("LaTeX")} · {t("Questions")} + {t("Solutions")}</option>
                    <option value="anki">{t("Export flashcards (Anki)") + " (.apkg)"}</option>
                  </select>
                  <button
                    type="button"
                    className="inline-flex items-center gap-1 rounded-lg border border-border px-2.5 py-2 font-medium hover:bg-muted disabled:opacity-50"
                    disabled={exporting}
                    onClick={() => void download()}
                  >
                    <Download size={14} aria-hidden="true" />
                    {t("Export")}{exporting && "…"}
                  </button>
                  {exportError && <span role="alert" className="text-destructive">{exportError}</span>}
                </div>
              )}
              {assets !== "ready" && (
                <p role="status" className="min-w-0 text-xs text-muted-foreground">
                  {assets === "loading"
                    ? t("Preparing print preview…")
                    : t("Some images or fonts are unavailable. Check the preview before printing.")}
                </p>
              )}
            </div>
            <button
              type="button"
              disabled={assets === "loading"}
              onClick={() => window.print()}
              className="inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-primary px-3 py-2 text-sm font-medium text-primary-foreground disabled:opacity-40"
            >
              <Printer size={15} aria-hidden="true" />
              {t("Print / PDF")}
            </button>
          </>
        }
      >
        <article ref={sheet} className={styles.sheet}>
          <h1 className={styles.title}>
            {worksheetTitle && worksheet ? worksheetTitle : sheetTitle}
          </h1>
          {worksheetTitle && worksheet && (
            <p className="mb-4 text-sm">
              {t("paper.points", { points: Number(entries.reduce((sum, entry) => sum + (entry.points ?? 0), 0).toPrecision(12)) })}
              {durationMinutes && ` · ${t("paper.duration", { minutes: durationMinutes })}`}
            </p>
          )}

          {showSummary && hasTopGuide && (
            <StudyGuideSection
              summary={studyGuide?.summary}
              analysis={studyGuide?.analysis}
              methodTable={studyGuide?.methodTable}
              sourceQuestion={studyGuide?.sourceQuestion}
              showSourceQuestion={summaryOnly}
              t={t}
            />
          )}

          {summaryOnly && (
            <ol className={styles.questions}>
              {entries.map((entry, index) => {
                const plan = entry.variant_plan;
                const hasItemPositioning = Boolean(
                  entry.focus?.trim() || entry.type_summary?.trim() || entry.variation?.trim(),
                );
                const hasEntryPlan = Boolean(
                  plan?.summary?.trim() || plan?.analysis?.trim() || plan?.method_table?.trim(),
                );
                if (!hasItemPositioning && !hasEntryPlan) return null;
                return (
                  <li key={entry.id} className={styles.question}>
                    <span className={styles.number} aria-hidden="true">
                      {index + 1}.
                    </span>
                    {hasItemPositioning && <EntryPositioningMeta entry={entry} t={t} />}
                    {hasEntryPlan && (
                      <StudyGuideSection
                        sourceQuestion={entry.question}
                        showSourceQuestion={!hasTopGuide}
                        summary={plan?.summary}
                        analysis={plan?.analysis}
                        methodTable={plan?.method_table}
                        t={t}
                      />
                    )}
                  </li>
                );
              })}
            </ol>
          )}

          {worksheet && (
            <ol className={styles.questions}>
              {entries.map((entry, index) => {
                const options = hasOriginalPdfQuestion(entry.question)
                  ? []
                  : Object.entries(entry.options ?? {})
                      .filter(([, value]) => value.trim().length > 0)
                      .sort(([a], [b]) => a.localeCompare(b, undefined, { numeric: true }));
                return (
                  <li key={entry.id} className={styles.question}>
                    <span className={styles.number} aria-hidden="true">
                      {index + 1}.
                    </span>
                    {showSummary && <EntryPositioningMeta entry={entry} t={t} />}
                    {entry.points !== undefined && (
                      <span className="float-end ms-3 text-sm">
                        {t("paper.points", { points: entry.points })}
                      </span>
                    )}
                    <PrintMarkdown content={entry.question} />
                    {options.length > 0 && (
                      <ul className={styles.options}>
                        {options.map(([label, value]) => (
                          <li key={label} className={styles.option}>
                            <span className={styles.label}>{label}.</span>
                            <PrintMarkdown content={value} />
                          </li>
                        ))}
                      </ul>
                    )}
                    {showSummary && entry.variant_plan && (
                      <StudyGuideSection
                        summary={entry.variant_plan.summary}
                        analysis={entry.variant_plan.analysis}
                        methodTable={entry.variant_plan.method_table}
                        t={t}
                      />
                    )}
                  </li>
                );
              })}
            </ol>
          )}

          {showAnswers && (
            <section
              className={`${styles.answerKey} ${worksheet ? "" : styles.solutionsOnly}`.trim()}
              aria-labelledby={worksheet ? answerHeadingId : undefined}
              aria-label={worksheet ? undefined : t("Answer and explanation")}
            >
              {worksheet && (
                <h2 id={answerHeadingId} className={styles.sectionTitle}>
                  {t("Answer and explanation")}
                </h2>
              )}
              <ol className={styles.questions}>
                {entries.map((entry, index) => {
                  const answer = entry.correct_answer?.trim() ?? "";
                  const explanation = entry.explanation?.trim() ?? "";
                  const formattedAnswer =
                    answer && entry.question_type === "coding" && !answer.startsWith("```")
                      ? `\`\`\`python\n${answer}\n\`\`\``
                      : answer;
                  return (
                    <li key={entry.id} className={styles.answerItem}>
                      <span className={styles.number} aria-hidden="true">
                        {index + 1}.
                      </span>
                      {showSummary && <EntryPositioningMeta entry={entry} t={t} />}
                      {showSummary && entry.variant_plan && (
                        <StudyGuideSection
                          summary={entry.variant_plan.summary}
                          analysis={entry.variant_plan.analysis}
                          methodTable={entry.variant_plan.method_table}
                          t={t}
                        />
                      )}
                      {formattedAnswer ? (
                        <div className={styles.answerRow}>
                          <span className={styles.answerLabel}>{t("Reference Answer")}:</span>
                          <div className={styles.answerBody}>
                            <PrintMarkdown content={formattedAnswer} />
                          </div>
                        </div>
                      ) : null}
                      {explanation ? (
                        <div className={styles.answerRow}>
                          <span className={styles.answerLabel}>{t("Explanation")}:</span>
                          <div className={styles.answerBody}>
                            <PrintMarkdown content={explanation} />
                          </div>
                        </div>
                      ) : null}
                      {!formattedAnswer && !explanation ? (
                        <p className={styles.emptyAnswer}>—</p>
                      ) : null}
                    </li>
                  );
                })}
              </ol>
            </section>
          )}
        </article>
      </Dialog>
    </div>,
    document.body,
  );
}
