"use client";

import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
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
import { ensureEntryExplanation, type NotebookEntry } from "@/lib/notebook-api";
import { hasOriginalPdfQuestion, practiceMarkdown } from "@/lib/practice-content";
import { rehypeDirAuto } from "@/lib/rehype-dir-auto";
import { Dialog } from "@/shared/ui/Dialog";
import styles from "./QuestionPrintPreview.module.css";

export type PrintableQuestionEntry = Pick<NotebookEntry, "id" | "question" | "options"> &
  Partial<
    Pick<
      NotebookEntry,
      "question_type" | "correct_answer" | "explanation" | "difficulty" | "variant_plan" | "parts"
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

function hasExplanation(value?: string) {
  const body = value?.split("\n").filter(line =>
    !/^\s*(?:【变式定位】|题源[：:]|原件\s*SHA-256[：:]|参考答案根据题干独立推导)/.test(line),
  ).join("\n").trim();
  return Boolean(body && !/^(n\/a|none|null|暂无解析|无解析|略|解析略|—)$/i.test(body));
}

function usePrintExplanations(entries: readonly PrintableQuestionEntry[], enabled: boolean) {
  const missing = useMemo(() => entries.filter(entry =>
    entry.id > 0 && (!hasExplanation(entry.explanation) ||
      entry.parts?.some(part => !hasExplanation(part.explanation))),
  ), [entries]);
  const [results, setResults] = useState<Record<number, string | null>>({});
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);

  const prepare = useCallback(async () => {
    if (active.current && !active.current.signal.aborted) return false;
    const controller = new AbortController();
    active.current = controller;
    const queue = missing.filter(({ id }) => results[id] === undefined);
    async function worker() {
      while (queue.length && !controller.signal.aborted) {
        const entry = queue.shift()!;
        let text: string | null = null;
        try {
          const data = await ensureEntryExplanation(entry.id, controller.signal);
          if (data.question === entry.question && hasExplanation(data.explanation)) {
            text = data.explanation;
          }
        } catch {
          // Leave the other answers available and let the learner retry just the gaps.
        }
        if (!controller.signal.aborted) setResults(prev => ({ ...prev, [entry.id]: text }));
      }
    }
    await Promise.all(Array.from({ length: Math.min(3, queue.length) }, worker));
    if (active.current === controller) active.current = null;
    return !controller.signal.aborted;
  }, [missing, results]);

  function retry() {
    setResults(current => Object.fromEntries(Object.entries(current).filter(([, v]) => v)));
  }

  const pending = missing.filter(({ id }) => results[id] === undefined).length;
  const failed = missing.filter(({ id }) => results[id] === null).length;
  useEffect(() => {
    if (enabled && pending) void prepare();
  }, [enabled, pending, prepare]);
  return { results, prepare, retry, pending, failed, total: missing.length };
}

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
  onSaved,
  worksheetTitle,
  durationMinutes,
  initialMode = "worksheet",
  showAnswerToggle = true,
  studyGuide,
}: {
  entries: readonly PrintableQuestionEntry[];
  onClose: () => void;
  onSaved?: () => void;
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
      if (pending && !(await prepare())) return;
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
  const [requested, setRequested] = useState(initialMode === "solutions");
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

  const showAnswers = solutionsMode || (worksheet && includeAnswers);
  // Unsaved variants use array positions as ids, never notebook ids.
  const { results, prepare, retry, pending, failed, total } = usePrintExplanations(
    entries, requested && !studyGuide,
  );
  const preparing = !studyGuide && pending > 0 && (requested || exporting);
  const showSummary =
    summaryOnly ||
    (hasAnyGuide &&
      ((worksheet && includeSummaryOnWorksheet) ||
        (solutionsMode && includeSummaryOnSolutions)));

  const sheetKey = `${entries.map(entry => entry.id).join(",")}:${mode}:${
    showAnswers ? "answers" : "sheet"
  }:${showSummary ? "guide" : "plain"}:${showAnswers ? pending : 0}`;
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
        onClose={() => {
          if (Object.values(results).some(Boolean)) onSaved?.();
          onClose();
        }}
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
                  onClick={() => {
                    setRequested(true);
                    setMode("solutions");
                  }}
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
              {worksheet && showAnswerToggle && entries.length > 0 && (
                <label className="inline-flex cursor-pointer select-none items-center gap-2 text-xs text-foreground">
                  <input
                    type="checkbox"
                    checked={includeAnswers}
                    onChange={event => {
                      setRequested(true);
                      setIncludeAnswers(event.target.checked);
                    }}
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
                    disabled={exporting || preparing}
                    onChange={e => setFormat(e.target.value as QuestionExportFormat)}
                  >
                    <option value="word">{t("Word")} · {t("Questions")} + {t("Solutions")}</option>
                    <option value="latex">{t("LaTeX")} · {t("Questions")} + {t("Solutions")}</option>
                    <option value="anki">{t("Export flashcards (Anki)") + " (.apkg)"}</option>
                  </select>
                  <button
                    type="button"
                    className="inline-flex items-center gap-1 rounded-lg border border-border px-2.5 py-2 font-medium hover:bg-muted disabled:opacity-50"
                    disabled={exporting || preparing}
                    onClick={() => void download()}
                  >
                    <Download size={14} aria-hidden="true" />
                    {t("Export")}{exporting && "…"}
                  </button>
                  {exportError && <span role="alert" className="text-destructive">{exportError}</span>}
                </div>
              )}
              {preparing ? (
                <p role="status" className="text-xs text-muted-foreground">
                  {t("Generating missing explanations ({{done}}/{{total}})", { done: total - pending, total })}
                </p>
              ) : failed > 0 && (
                <div role="alert" className="flex items-center gap-2 text-xs text-destructive">
                  {t("Missing explanations for questions {{numbers}}", {
                    numbers: entries.flatMap((entry, i) => results[entry.id] === null ? [i + 1] : []).join(", "),
                  })}
                  <button
                    type="button"
                    className="underline"
                    disabled={exporting}
                    onClick={() => {
                      setRequested(true);
                      retry();
                    }}
                  >
                    {t("Retry")}
                  </button>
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
              disabled={assets === "loading" || (showAnswers && preparing)}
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
                  const explanation = results[entry.id] ||
                    (hasExplanation(entry.explanation) ? entry.explanation?.trim() : "");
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
