"use client";

import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import ReactMarkdown from "react-markdown";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import { Printer } from "lucide-react";
import { useTranslation } from "react-i18next";
import "katex/dist/katex.min.css";
import { hasMarkdownMath, processMarkdownContent } from "@/lib/latex";
import { markdownUrlTransform, normalizeMarkdownForDisplay } from "@/lib/markdown-display";
import type { NotebookEntry } from "@/lib/notebook-api";
import { hasOriginalPdfQuestion, practiceMarkdown } from "@/lib/practice-content";
import { rehypeDirAuto } from "@/lib/rehype-dir-auto";
import { Dialog } from "@/shared/ui/Dialog";
import styles from "./QuestionPrintPreview.module.css";

export type PrintableQuestionEntry = Pick<NotebookEntry, "id" | "question" | "options"> &
  Partial<Pick<NotebookEntry, "question_type" | "correct_answer" | "explanation">>;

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

export default function QuestionPrintPreview({
  entries,
  onClose,
}: {
  entries: readonly PrintableQuestionEntry[];
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const answerHeadingId = useId();
  const sheet = useRef<HTMLElement>(null);
  const [includeAnswers, setIncludeAnswers] = useState(false);
  const hasAnyAnswers = entries.some(entry =>
    Boolean(entry.correct_answer?.trim() || entry.explanation?.trim()),
  );
  const showAnswers = includeAnswers && hasAnyAnswers;
  const sheetKey = `${entries.map(entry => entry.id).join(",")}:${showAnswers ? "answers" : "sheet"}`;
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

  return createPortal(
    <div className={styles.host}>
      <Dialog
        open
        title={t("Print selected questions")}
        size="xl"
        className={styles.dialog}
        closeLabel={t("Close")}
        onClose={onClose}
        footer={
          <>
            <div className="mr-auto flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
              {hasAnyAnswers && (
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
          <h1 className={styles.title}>{t("Practice worksheet")}</h1>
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
                </li>
              );
            })}
          </ol>

          {showAnswers && (
            <section className={styles.answerKey} aria-labelledby={answerHeadingId}>
              <h2 id={answerHeadingId} className={styles.sectionTitle}>
                {t("Answer and explanation")}
              </h2>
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
