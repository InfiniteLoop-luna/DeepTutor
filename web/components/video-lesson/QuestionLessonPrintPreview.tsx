"use client";

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import ReactMarkdown from "react-markdown";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import { ArrowDown, Printer } from "lucide-react";
import { useTranslation } from "react-i18next";
import "katex/dist/katex.min.css";
import { hasMarkdownMath, processMarkdownContent } from "@/lib/latex";
import { markdownUrlTransform, normalizeMarkdownForDisplay } from "@/lib/markdown-display";
import { practiceMarkdown } from "@/lib/practice-content";
import {
  questionLessonFigureUrl,
  type LessonBeat,
  type QuestionLesson,
} from "@/lib/question-lesson-api";
import { rehypeDirAuto } from "@/lib/rehype-dir-auto";
import { Dialog } from "@/shared/ui/Dialog";
import styles from "@/components/space/question-bank/QuestionPrintPreview.module.css";
import { LessonVisual, useSceneTitle } from "./QuestionLessonContent";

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

function PrintBeatVisual({ beat }: { beat: LessonBeat }) {
  const { t } = useTranslation();
  if (beat.visual?.kind === "coordinates") {
    return (
      <div className={styles.lessonVisualBox}>
        <LessonVisual beat={beat} />
      </div>
    );
  }
  if (beat.interval) {
    const { interval } = beat;
    return (
      <div className={styles.lessonVisualBox}>
        <div className="overflow-hidden rounded-xl border border-[#d5e1db] bg-[#f6faf8] py-1">
          <div
            role="img"
            aria-label={t("Number line")}
            className="relative mx-auto mt-3 h-20 w-[78%] text-[#17233b]"
          >
            <div className="absolute inset-x-0 top-5 h-0.5 bg-[#40536a]" />
            <div className="absolute right-0 top-[14px] h-3.5 w-3.5 rotate-45 border-r-2 border-t-2 border-[#40536a]" />
            <div className="absolute left-[24%] right-[24%] top-[18px] h-1 rounded-full bg-[#267a66]" />
            <span className="absolute -right-4 top-6 text-base italic">{interval.variable}</span>
            {[
              { label: interval.low, closed: interval.low_closed, position: "left-[24%]" },
              { label: interval.high, closed: interval.high_closed, position: "left-[76%]" },
            ].map(mark => (
              <div
                key={mark.position}
                className={`absolute top-[12px] -translate-x-1/2 text-center ${mark.position}`}
              >
                <div
                  className={`mx-auto size-3.5 rounded-full border-[3px] border-[#267a66] ${
                    mark.closed ? "bg-[#267a66]" : "bg-[#f6faf8]"
                  }`}
                />
                <div className="mt-0.5 text-[10pt]">
                  <PrintMarkdown content={`$${mark.label}$`} />
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    );
  }
  if (beat.visual?.kind === "flow") {
    return (
      <div className={styles.lessonVisualBox}>
        <ol className="space-y-1.5 rounded-xl border border-[#d5e1db] bg-[#f6faf8] p-2.5 text-center text-[10pt] text-[#17233b]">
          {beat.visual.nodes.map((node, index) => (
            <li key={index}>
              {index > 0 && (
                <ArrowDown aria-hidden size={14} className="mx-auto mb-1 text-[#267a66]" />
              )}
              <div className="rounded-md border border-[#d5e1db] bg-white px-2 py-1">
                <PrintMarkdown content={node} />
              </div>
            </li>
          ))}
        </ol>
      </div>
    );
  }
  return null;
}

export default function QuestionLessonPrintPreview({
  lesson,
  onClose,
}: {
  lesson: QuestionLesson;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const sceneTitle = useSceneTitle();
  const sheet = useRef<HTMLElement>(null);
  const [includeQuestion, setIncludeQuestion] = useState(true);
  const [includeDiagrams, setIncludeDiagrams] = useState(true);

  const [questionScene, ...steps] = lesson.scenes;
  const hasAnyDiagrams = steps.some(scene =>
    scene.beats.some(beat => Boolean(beat.visual || beat.interval)),
  );
  const showDiagrams = includeDiagrams && hasAnyDiagrams;

  const sheetKey = `${lesson.entry_id}:${lesson.version}:${
    includeQuestion ? "q" : "noq"
  }:${showDiagrams ? "diag" : "text"}`;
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
        title={t("Print illustrated solution")}
        size="xl"
        className={styles.dialog}
        closeLabel={t("Close")}
        onClose={onClose}
        footer={
          <>
            <div className="mr-auto flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
              <label className="inline-flex cursor-pointer select-none items-center gap-2 text-xs text-foreground">
                <input
                  type="checkbox"
                  checked={includeQuestion}
                  onChange={event => setIncludeQuestion(event.target.checked)}
                  className="h-3.5 w-3.5 rounded accent-[var(--primary)]"
                />
                {t("Include question")}
              </label>
              {hasAnyDiagrams && (
                <label className="inline-flex cursor-pointer select-none items-center gap-2 text-xs text-foreground">
                  <input
                    type="checkbox"
                    checked={includeDiagrams}
                    onChange={event => setIncludeDiagrams(event.target.checked)}
                    className="h-3.5 w-3.5 rounded accent-[var(--primary)]"
                  />
                  {t("Include diagrams")}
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
          <h1 className={styles.title}>{t("AI illustrated solution")}</h1>
          {lesson.textbook && <p className={styles.lessonTextbook}>{lesson.textbook}</p>}

          {includeQuestion && questionScene && (
            <section className={styles.lessonQuestionBox} aria-label={t("Question")}>
              <p className={styles.guideHeading}>{t("Question")}</p>
              {questionScene.beats.map(beat => (
                <PrintMarkdown key={beat.id} content={beat.markdown} />
              ))}
              {lesson.has_figure && (
                // Native <img> so print readiness waits on complete/naturalWidth accurately.
                // eslint-disable-next-line @next/next/no-img-element
                <img
                  src={questionLessonFigureUrl(lesson)}
                  alt={t("Question figure")}
                  className={styles.lessonFigure}
                />
              )}
            </section>
          )}

          <ol className={styles.lessonSteps}>
            {steps.map((scene, index) => (
              <li
                key={scene.id}
                className={`${styles.lessonStep} ${
                  scene.kind === "answer" ? styles.lessonStepAnswer : ""
                }`.trim()}
              >
                <h2 className={styles.lessonStepTitle}>{sceneTitle(scene, index + 1)}</h2>
                {scene.beats.map(beat => {
                  const hasVisual = showDiagrams && Boolean(beat.visual || beat.interval);
                  return (
                    <div
                      key={beat.id}
                      className={`${styles.lessonBeat} ${
                        hasVisual ? styles.lessonBeatWithVisual : ""
                      }`.trim()}
                    >
                      <div className="min-w-0">
                        <PrintMarkdown content={beat.markdown} />
                      </div>
                      {hasVisual && <PrintBeatVisual beat={beat} />}
                    </div>
                  );
                })}
                {scene.kind === "answer" && lesson.reference_answer && (
                  <div className={styles.lessonRefAnswer}>
                    <span className={styles.answerLabel}>
                      {t("Question bank reference answer")}:{" "}
                    </span>
                    <PrintMarkdown content={lesson.reference_answer} />
                  </div>
                )}
              </li>
            ))}
          </ol>
        </article>
      </Dialog>
    </div>,
    document.body,
  );
}
