"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import QuestionParts from "./QuestionParts";
import { useTranslation } from "react-i18next";
import Markdown from "@/components/common/MarkdownRenderer";
import { practiceRoute, questionBankRoute } from "@/lib/learning-routes";
import {
  checkPracticePaperAnswer,
  getPracticePaper,
  listPracticePapers,
  listPracticeExams,
  type PracticeExamPage,
  type PracticePaper,
  type PracticePaperPage,
  type PracticePaperQuestion,
  type PracticePaperResult,
} from "@/lib/practice-api";
import { hasOriginalPdfQuestion, practiceMarkdown } from "@/lib/practice-content";
import { LearningErrorState, LearningShell, LearningSkeleton } from "../LearningShell";

const BUTTON =
  "rounded-lg border border-border px-3 py-1.5 text-sm hover:bg-muted disabled:opacity-40";
const PAGE_SIZE = 10;

export function OpenedPracticePapers({ workspaceId, exams = false }: { workspaceId: string; exams?: boolean }) {
  const { t, i18n } = useTranslation();
  const heading = exams ? "opened-exams" : "opened-papers";
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<PracticePaperPage | PracticeExamPage | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    const list = exams ? listPracticeExams : listPracticePapers;
    list(offset, PAGE_SIZE, workspaceId).then(
      data => {
        if (active) setPage(data);
      },
      err => {
        if (active) setError(String(err instanceof Error ? err.message : err));
      }
    );
    return () => {
      active = false;
    };
  }, [offset, workspaceId, retry, exams]);
  function goToPage(nextOffset: number) {
    setPage(null);
    setOffset(nextOffset);
  }
  if (offset && !page && !error) return <LearningSkeleton count={1} />;
  if (!error && !page?.total) return null;
  return (
    <section className="mt-8 space-y-3" aria-labelledby={heading}>
      <h2 id={heading} className="text-base font-semibold">
        {t(exams ? "exam.history" : "paper.history")}
      </h2>
      {error && (
        <LearningErrorState
          message={error}
          onRetry={() => {
            setError("");
            setRetry(n => n + 1);
          }}
        />
      )}
      {page && (
        <>
          <ul className="divide-y divide-border">
            {page.items.map(paper => (
              <li key={paper.id}>
                <Link
                  className="flex flex-wrap items-baseline justify-between gap-2 py-3 text-sm hover:underline"
                  href={practiceRoute(
                    new URLSearchParams({ [exams ? "exam" : "paper"]: paper.id, dt_workspace: workspaceId }),
                    workspaceId
                  )}
                >
                  <span className="break-words font-medium">{paper.name}</span>
                  <span className="text-xs text-muted-foreground">
                    {t("paper.count", { total: paper.question_count })} ·{" "}
                    {new Date(("started_at" in paper ? paper.started_at : paper.created_at) * 1000).toLocaleString(i18n.language)}
                    {"submitted_at" in paper && (
                      <span className="ml-2 font-medium text-primary">
                        {t(paper.submitted_at === null ? "exam.resume" : "exam.report")}
                      </span>
                    )}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
          {page.total > PAGE_SIZE && (
            <div className="flex gap-2">
              <button
                className={BUTTON}
                disabled={!offset}
                onClick={() => goToPage(offset - PAGE_SIZE)}
              >
                {t("Previous page")}
              </button>
              <button
                className={BUTTON}
                disabled={offset + PAGE_SIZE >= page.total}
                onClick={() => goToPage(offset + PAGE_SIZE)}
              >
                {t("Next page")}
              </button>
            </div>
          )}
        </>
      )}
    </section>
  );
}

export function PracticePaperView({ id, workspaceId }: { id: string; workspaceId: string }) {
  const { t, i18n } = useTranslation();
  const [paper, setPaper] = useState<PracticePaper | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    getPracticePaper(id, workspaceId).then(
      value => {
        if (active) setPaper(value);
      },
      err => {
        if (active) setError(String(err instanceof Error ? err.message : err));
      }
    );
    return () => {
      active = false;
    };
  }, [id, workspaceId, retry]);
  const setsUrl = questionBankRoute(
    new URLSearchParams({ view: "sets", dt_workspace: workspaceId }),
    workspaceId
  );
  return (
    <LearningShell
      title={paper?.name ?? t("paper.title")}
      subtitle={
        paper &&
        [
          t("paper.count", { total: paper.items.length }),
          t("paper.points", {
            points: paper.items
              .reduce((sum, item) => sum + item.points, 0)
              .toLocaleString(i18n.language),
          }),
          paper.duration_minutes && t("paper.duration", { minutes: paper.duration_minutes }),
        ]
          .filter(Boolean)
          .join(" · ")
      }
      action={
        <Link className={BUTTON} href={setsUrl}>
          {t("paper.back")}
        </Link>
      }
    >
      {error && (
        <LearningErrorState
          message={error}
          onRetry={() => {
            setError("");
            setRetry(n => n + 1);
          }}
        />
      )}
      {!error && !paper && <LearningSkeleton />}
      {paper && (
        <ol className="space-y-4">
          {paper.items.map((item, i) => (
            <li key={item.entry_id} className="rounded-xl border border-border bg-card p-4 sm:p-6">
              <PaperQuestion paperId={id} item={item} position={i + 1} workspaceId={workspaceId} />
            </li>
          ))}
        </ol>
      )}
    </LearningShell>
  );
}

function PaperQuestion({
  paperId,
  item,
  position,
  workspaceId,
}: {
  paperId: string;
  item: PracticePaperQuestion;
  position: number;
  workspaceId: string;
}) {
  const { t, i18n } = useTranslation();
  const [answer, setAnswer] = useState("");
  const [result, setResult] = useState<PracticePaperResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const multi = item.multiple_select;
  const choices = Object.entries(item.options);
  const originalPdf = hasOriginalPdfQuestion(item.question);
  async function check() {
    if (busy || !answer.trim()) return;
    setBusy(true);
    setError("");
    try {
      setResult(await checkPracticePaperAnswer(paperId, item.entry_id, answer, workspaceId));
    } catch (err) {
      setError(String(err instanceof Error ? err.message : err));
    } finally {
      setBusy(false);
    }
  }
  const markdown = (content: string) => (
    <Markdown
      content={practiceMarkdown(content, workspaceId)}
      allowHtml={false}
      learningTextSize={16}
    />
  );
  return (
    <>
      <h2 className="mb-3 flex items-baseline justify-between gap-3 font-semibold">
        {t("paper.question", { number: position })}
        <span className="text-sm font-normal text-muted-foreground">
          {t("paper.points", { points: item.points })}
        </span>
      </h2>
      {markdown(item.shared_stem || item.question)}
      <fieldset disabled={busy || !!result} className="my-4 space-y-2">
        <legend className="mb-2 text-sm font-medium">
          {t(multi ? "Select all correct answers" : "Your answer")}
        </legend>
        {item.parts?.length ? (
          <QuestionParts parts={item.parts} answer={answer} renderContent={markdown}
            onChange={setAnswer} disabled={busy || !!result} results={result?.part_results} />
        ) : choices.length ? (
          choices.map(([key, value]) => {
            const selected = multi ? answer.split(",").includes(key) : answer === key;
            return (
              <label
                key={key}
                className="flex items-baseline gap-2 rounded-lg border border-border p-2 text-sm"
              >
                <input
                  type={multi ? "checkbox" : "radio"}
                  name={`paper-${item.entry_id}`}
                  checked={selected}
                  onChange={() =>
                    setAnswer(
                      multi
                        ? choices
                            .filter(([k]) =>
                              k === key ? !selected : answer.split(",").includes(k)
                            )
                            .map(([k]) => k)
                            .join(",")
                        : key
                    )
                  }
                />
                <span>{key}</span>
                {!originalPdf && markdown(value)}
              </label>
            );
          })
        ) : (
          <textarea
            aria-label={t("Your answer")}
            value={answer}
            onChange={e => setAnswer(e.target.value)}
            className="w-full rounded-lg border border-border bg-background p-2 text-sm"
            rows={2}
          />
        )}
      </fieldset>
      {!result && (
        <button
          type="button"
          className={BUTTON}
          disabled={busy || !answer.trim()}
          onClick={() => void check()}
        >
          {t(busy ? "Checking…" : "Check answer")}
        </button>
      )}
      {error && (
        <p role="alert" className="mt-2 text-sm text-destructive">
          {error}
        </p>
      )}
      {result && (
        <div className="space-y-2 rounded-lg bg-muted/50 p-3 text-sm">
          <p role="status" className="font-medium">
            {t(
              result.verdict === "correct"
                ? "Correct"
                : result.verdict === "incorrect"
                  ? "Incorrect"
                  : result.verdict === "partial"
                    ? "Partially correct"
                    : "paper.manual"
            )}
            {result.earned_points !== null &&
              ` · ${result.earned_points.toLocaleString(i18n.language)} / ${result.points.toLocaleString(i18n.language)}`}
          </p>
          <h3 className="font-medium">{t("Reference Answer")}</h3>
          {markdown(
            result.correct_answer ||
              t("No reference answer was saved. Use the original source to check your work.")
          )}
          {result.explanation && markdown(result.explanation)}
        </div>
      )}
    </>
  );
}
