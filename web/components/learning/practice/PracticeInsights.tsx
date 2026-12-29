"use client";

import { useEffect, useId, useRef, useState } from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useTranslation } from "react-i18next";
import {
  AlertTriangle,
  BarChart3,
  ChartNoAxesCombined,
  ChevronRight,
  Flame,
  GraduationCap,
  Layers,
  Loader2,
  Play,
  RefreshCw,
  Sparkles,
} from "lucide-react";
import { masterySessionsRoute, practiceRoute } from "@/lib/learning-routes";
import { ERROR_CAUSE_LABELS, type ErrorCause } from "@/lib/notebook-api";
import { notify } from "@/lib/notifications";
import { setPendingPrompt } from "@/lib/pending-prompt";
import Tooltip from "@/shared/ui/Tooltip";
import {
  getPracticeAnalytics,
  launchPracticeMasteryHandoff,
  type PracticeAnalytics,
  type PracticeCurriculumChapterNode,
  type PracticeCurriculumSubjectNode,
  type PracticeErrorCauseTrend,
  type PracticeFirstAttemptCoverage,
  type PracticeMetric,
  type PracticeStubbornQuestion,
} from "@/lib/practice-api";

const QuestionLessonDialog = dynamic(
  () => import("@/components/video-lesson/QuestionLessonDialog"),
  { ssr: false }
);

const METRICS: { key: PracticeMetric; label: string; color: string }[] = [
  { key: "questions", label: "New questions", color: "#4f70d9" },
  { key: "mistakes", label: "New mistakes", color: "#d08732" },
  { key: "reviews", label: "Review submissions", color: "#329080" },
];
const SOURCES: Record<string, string> = {
  mastery_path: "Mastery Path",
  book: "Book",
  deep_question: "Deep Question",
  immersive_reading: "Immersive Reading",
  partner_chat: "Partner Chat",
  chat: "Chat",
  import: "Imported",
  manual: "Manual",
};
const CAUSE_COLORS: Record<ErrorCause, string> = {
  careless_reading: "#d97706",
  concept_confusion: "#dc2626",
  strategy_stuck: "#7c3aed",
  formula_misuse: "#2563eb",
  calculation_slip: "#0891b2",
  incomplete_cases: "#db2777",
};

const number = (value: number) => value.toLocaleString();
const percent = (ratio: number | null | undefined) =>
  ratio === null || ratio === undefined ? "—" : `${Math.round(ratio * 100)}%`;
const dateLabel = (date: string) =>
  new Date(`${date}T12:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" });

function masteryTone(accuracy: number | null, unresolved: number) {
  if (accuracy === null) {
    return {
      tile: "border-border bg-muted/40 text-muted-foreground",
      bar: "bg-muted-foreground/40",
    };
  }
  if (accuracy >= 0.8 && unresolved === 0) {
    return {
      tile: "border-emerald-500/30 bg-emerald-500/10 text-emerald-800 dark:text-emerald-300",
      bar: "bg-emerald-500",
    };
  }
  if (accuracy >= 0.6) {
    return {
      tile: "border-amber-500/30 bg-amber-500/10 text-amber-800 dark:text-amber-300",
      bar: "bg-amber-500",
    };
  }
  return {
    tile: "border-rose-500/30 bg-rose-500/10 text-rose-800 dark:text-rose-300",
    bar: "bg-rose-500",
  };
}

export function PracticeInsights({ revision }: { revision: number }) {
  const { t } = useTranslation();
  const search = useSearchParams();
  const router = useRouter();
  const days = [7, 30, 90].includes(Number(search.get("stats_days")))
    ? Number(search.get("stats_days"))
    : 30;
  const metric = METRICS.find(item => item.key === search.get("stats_metric")) || METRICS[0];
  const style = search.get("stats_chart") === "bars" ? "bars" : "line";
  const [result, setResult] = useState<{ scope: string; data: PracticeAnalytics } | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [retry, setRetry] = useState(0);
  const [lessonEntryId, setLessonEntryId] = useState<number | null>(null);
  const scope = String(days);
  const data = result?.scope === scope ? result.data : null;

  function setView(key: string, value: string) {
    const query = new URLSearchParams(search.toString());
    query.set(key, value);
    router.replace(practiceRoute(query), { scroll: false });
  }

  useEffect(() => {
    let active = true;
    let sequence = 0;
    async function load() {
      const request = ++sequence;
      setLoading(true);
      try {
        const next = await getPracticeAnalytics(days);
        if (active && request === sequence) {
          setResult({ scope, data: next });
          setError("");
        }
      } catch (err) {
        if (active && request === sequence)
          setError(err instanceof Error ? err.message : String(err));
      } finally {
        if (active && request === sequence) setLoading(false);
      }
    }
    void load();
    const refresh = () => {
      if (!document.hidden) void load();
    };
    window.addEventListener("focus", refresh);
    const timer = window.setInterval(refresh, 60000);
    return () => {
      active = false;
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, [days, scope, revision, retry]);

  const total = data?.totals[metric.key] || 0;
  const sources = [...(data?.sources || [])]
    .filter(row => row[metric.key] > 0)
    .sort((a, b) => b[metric.key] - a[metric.key]);

  const hasCognitiveDiagnostics = Boolean(
    data &&
      (data.first_attempt_coverage !== undefined ||
        data.curriculum_mastery !== undefined ||
        data.error_cause_trend !== undefined ||
        data.stubborn_questions !== undefined)
  );

  return (
    <div className="mb-5 space-y-4">
      <section
        aria-label={t("Practice activity")}
        className="overflow-hidden rounded-2xl border border-border bg-card"
      >
        <div className="flex flex-wrap items-center justify-between gap-3 px-5 pt-5">
          <div>
            <h2 className="text-sm font-semibold">{t("Practice activity")}</h2>
            <p className="mt-1 text-xs text-muted-foreground">
              {data
                ? `${dateLabel(data.start_date)} – ${dateLabel(data.end_date)}`
                : t("Daily activity and sources")}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <select
              aria-label={t("Statistics period")}
              value={days}
              onChange={e => setView("stats_days", e.target.value)}
              className="h-9 rounded-lg border border-border bg-background px-2 text-xs"
            >
              {[7, 30, 90].map(value => (
                <option key={value} value={value}>
                  {t("Last {{count}} days", { count: value })}
                </option>
              ))}
            </select>
            <div
              className="flex rounded-lg border border-border p-0.5"
              role="group"
              aria-label={t("Chart style")}
            >
              {(["line", "bars"] as const).map(value => (
                <Tooltip key={value} label={t(value === "line" ? "Line chart" : "Bar chart")}>
                  <button
                    type="button"
                    aria-pressed={style === value}
                    aria-label={t(value === "line" ? "Line chart" : "Bar chart")}
                    onClick={() => setView("stats_chart", value)}
                    className={`rounded-md p-2 ${style === value ? "bg-muted text-foreground" : "text-muted-foreground hover:text-foreground"}`}
                  >
                    {value === "line" ? <ChartNoAxesCombined size={15} /> : <BarChart3 size={15} />}
                  </button>
                </Tooltip>
              ))}
            </div>
          </div>
        </div>
        <div className="mt-4 grid grid-cols-3 border-b border-border px-3">
          {METRICS.map(item => (
            <button
              key={item.key}
              type="button"
              aria-pressed={metric.key === item.key}
              onClick={() => setView("stats_metric", item.key)}
              className={`relative min-w-0 px-2 pb-4 pt-2 text-left sm:px-3 ${metric.key === item.key ? "text-foreground" : "text-muted-foreground hover:text-foreground"}`}
            >
              <span className="flex items-center gap-1.5 text-[11px] sm:text-xs">
                <span
                  className="h-1.5 w-1.5 shrink-0 rounded-full"
                  style={{ background: item.color }}
                />
                {t(item.label)}
              </span>
              <span className="mt-2 block text-2xl font-semibold tabular-nums tracking-tight">
                {data ? number(data.totals[item.key]) : "—"}
              </span>
              {metric.key === item.key && (
                <span
                  className="absolute inset-x-2 bottom-0 h-0.5 rounded-t"
                  style={{ background: item.color }}
                />
              )}
            </button>
          ))}
        </div>
        {error && (
          <div
            role="alert"
            className="flex items-center justify-between gap-3 px-5 pt-3 text-xs text-muted-foreground"
          >
            <span>
              {data
                ? t("Could not refresh statistics. Showing the last loaded data.")
                : t("Could not load statistics.")}{" "}
              {error}
            </span>
            <button
              type="button"
              onClick={() => setRetry(value => value + 1)}
              className="inline-flex shrink-0 items-center gap-1 underline"
            >
              <RefreshCw size={12} />
              {t("Retry")}
            </button>
          </div>
        )}
        {data ? (
          <div className="grid lg:grid-cols-[minmax(0,1fr)_240px]">
            <div className="min-w-0 px-4 pb-3 pt-4 sm:px-5">
              <DailyChart
                rows={data.daily}
                metric={metric.key}
                color={metric.color}
                label={t(metric.label)}
                style={style}
              />
            </div>
            <div className="border-t border-border px-5 py-4 lg:border-l lg:border-t-0">
              <div className="mb-4 flex items-center justify-between gap-2 text-xs">
                <h3 className="font-medium">{t("Sources in this period")}</h3>
                <span className="text-muted-foreground">{t(metric.label)}</span>
              </div>
              {sources.length ? (
                <ul className="space-y-3.5">
                  {sources.map(source => (
                    <li key={source.source}>
                      <div className="mb-1.5 flex items-center justify-between gap-3 text-xs">
                        <span>{t(SOURCES[source.source] || "Other")}</span>
                        <span className="whitespace-nowrap tabular-nums">
                          {number(source[metric.key])}
                          <span className="ml-2 text-muted-foreground">
                            {Math.round((source[metric.key] / total) * 100)}%
                          </span>
                        </span>
                      </div>
                      <div className="h-1 overflow-hidden rounded-full bg-muted">
                        <div
                          className="h-full rounded-full"
                          style={{
                            width: `${(source[metric.key] / total) * 100}%`,
                            background: metric.color,
                            opacity: 0.8,
                          }}
                        />
                      </div>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="py-6 text-center text-xs text-muted-foreground">
                  {t("No activity in this period")}
                </p>
              )}
            </div>
          </div>
        ) : (
          <div
            role="status"
            className="flex h-52 items-center justify-center text-sm text-muted-foreground"
          >
            {loading ? t("Loading…") : t("Statistics unavailable")}
          </div>
        )}
        <div className="border-t border-border px-5 py-3 text-[11px] leading-relaxed text-muted-foreground">
          {t(
            "New mistakes count each question once, on its first wrong day. Reviews count saved submissions. Deleted questions are excluded."
          )}
          {data && (
            <details className="mt-2">
              <summary className="w-fit cursor-pointer font-medium hover:text-foreground">
                {t("View daily data")}
              </summary>
              <div className="mt-2 max-h-60 overflow-auto">
                <table className="w-full text-right tabular-nums">
                  <caption className="sr-only">{t("Daily practice data")}</caption>
                  <thead className="sticky top-0 bg-card">
                    <tr>
                      <th scope="col" className="py-2 text-left">
                        {t("Date")}
                      </th>
                      {METRICS.map(item => (
                        <th key={item.key} scope="col">
                          {t(item.label)}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {data.daily.map(row => (
                      <tr key={row.date} className="border-t border-border/60">
                        <th scope="row" className="py-2 text-left font-normal">
                          {row.date}
                        </th>
                        {METRICS.map(item => (
                          <td key={item.key}>{number(row[item.key])}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          )}
        </div>
      </section>

      {data && hasCognitiveDiagnostics && (
        <>
          <div className="grid gap-4 lg:grid-cols-2">
            <CurriculumMasteryCard
              averageRetention={data.average_retention}
              retentionCount={data.retention_count ?? 0}
              subjects={data.curriculum_mastery ?? []}
              coverage={data.first_attempt_coverage ?? null}
              unassigned={data.unassigned_section_questions ?? 0}
            />
            {data.error_cause_trend && (
              <ErrorCauseTrendCard trend={data.error_cause_trend} />
            )}
          </div>
          <StubbornTop10Card
            items={data.stubborn_questions ?? []}
            onOpenLesson={entryId => setLessonEntryId(entryId)}
          />
        </>
      )}

      {lessonEntryId !== null && (
        <QuestionLessonDialog
          entryId={lessonEntryId}
          onClose={() => setLessonEntryId(null)}
        />
      )}
    </div>
  );
}

function CurriculumMasteryCard({
  averageRetention,
  retentionCount,
  subjects,
  coverage,
  unassigned,
}: {
  subjects: PracticeCurriculumSubjectNode[];
  averageRetention?: number | null;
  retentionCount: number;
  coverage: PracticeFirstAttemptCoverage | null;
  unassigned: number;
}) {
  const { t } = useTranslation();
  const router = useRouter();
  const [launchingNodeId, setLaunchingNodeId] = useState<string | null>(null);

  const handleStudyNode = async (nodeId: string) => {
    if (launchingNodeId) return;
    setLaunchingNodeId(nodeId);
    try {
      const handoff = await launchPracticeMasteryHandoff({ node_id: nodeId });
      if (handoff.opening_message) {
        setPendingPrompt(handoff.opening_message, "mastery_path");
      }
      router.push(masterySessionsRoute(handoff.path_id));
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), { tone: "error" });
    } finally {
      setLaunchingNodeId(null);
    }
  };

  return (
    <section
      aria-label={t("Curriculum mastery heatmap")}
      className="flex flex-col justify-between rounded-2xl border border-border bg-card p-5"
    >
      <div>
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h3 className="flex items-center gap-2 text-sm font-semibold">
              <Layers size={15} className="text-primary" />
              {t("Curriculum mastery heatmap")}
            </h3>
            <p className="mt-1 text-xs text-muted-foreground">
              {t("First-attempt accuracy and unresolved mistakes across chapters and sections")}
            </p>
          </div>
          {coverage && (
            <span className="rounded-lg border border-border bg-muted/40 px-2.5 py-1 text-xs font-medium tabular-nums">
              {t("First-attempt accuracy")}: {percent(coverage.first_attempt_accuracy)}
            </span>
          )}
        </div>

        {subjects.length > 0 ? (
          <div className="mt-4 max-h-80 space-y-3 overflow-auto pr-1">
            {subjects.map(subject => (
              <div key={subject.id} className="space-y-2">
                <div className="flex items-center justify-between gap-2 text-xs font-semibold">
                  <span>{t(subject.title)}</span>
                  <span className="tabular-nums text-muted-foreground">
                    {percent(subject.first_attempt_accuracy)} ·{" "}
                    {t("{{count}} questions", { count: subject.total })}
                    {subject.average_retention != null && (
                      <> · {t("Retention {{percent}}", { percent: percent(subject.average_retention) })}</>
                    )}
                  </span>
                </div>
                <div className="space-y-1.5">
                  {subject.chapters.map(chapter => (
                    <ChapterHeatmapRow
                      key={chapter.id}
                      chapter={chapter}
                      launchingNodeId={launchingNodeId}
                      onStudyNode={handleStudyNode}
                    />
                  ))}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <p className="py-8 text-center text-xs text-muted-foreground">
            {t("Assign textbook chapters to questions to unlock the mastery heatmap.")}
          </p>
        )}
      </div>

      <div className="mt-4 space-y-1 border-t border-border pt-3 text-[11px] leading-relaxed text-muted-foreground">
        {coverage && (
          <p>
            {t(
              "First-attempt accuracy covers {{covered}} of {{total}} questions ({{unattempted}} unattempted, {{legacy}} multi-attempt legacy records excluded).",
              {
                covered: coverage.covered_questions,
                total: coverage.total_questions,
                unattempted: coverage.unattempted_questions,
                legacy: coverage.legacy_overwritten_questions,
              }
            )}
          </p>
        )}
        <p>
          {unassigned > 0
            ? `${t("{{count}} questions not yet assigned to a textbook section.", { count: unassigned })} `
            : ""}
          {t("Estimated retention · {{percent}} across {{count}} reviewed questions", {
            percent: percent(averageRetention), count: retentionCount,
          })}
        </p>
      </div>
    </section>
  );
}

function ChapterHeatmapRow({
  chapter,
  launchingNodeId,
  onStudyNode,
}: {
  chapter: PracticeCurriculumChapterNode;
  launchingNodeId: string | null;
  onStudyNode: (nodeId: string) => Promise<void>;
}) {
  const { t } = useTranslation();
  const tone = masteryTone(chapter.first_attempt_accuracy, chapter.unresolved);
  const label = [chapter.number, chapter.title].filter(Boolean).join(" ");
  const isWeak =
    chapter.unresolved > 0 ||
    chapter.mistakes > 0 ||
    (chapter.first_attempt_accuracy !== null && chapter.first_attempt_accuracy < 0.85);
  const chapterTopic = chapter.mastery_topic;
  return (
    <details className="group rounded-xl border border-border bg-background/50">
      <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-3 py-2 text-xs">
        <span className="flex min-w-0 items-center gap-1.5 font-medium">
          <ChevronRight
            size={13}
            className="shrink-0 text-muted-foreground transition group-open:rotate-90"
          />
          <span className="truncate">{label}</span>
        </span>
        <span className="flex max-w-[68%] shrink-0 flex-wrap items-center justify-end gap-1.5 tabular-nums">
          {chapter.average_retention != null && (
            <span className="text-muted-foreground">
              {t("Retention {{percent}}", { percent: percent(chapter.average_retention) })}
            </span>
          )}
          {chapter.unresolved > 0 && (
            <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10.5px] font-medium text-amber-800 dark:text-amber-300">
              {t("{{count}} unresolved", { count: chapter.unresolved })}
            </span>
          )}
          {chapterTopic?.complete ? (
            <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10.5px] font-medium text-emerald-700 dark:text-emerald-300">
              {t("Topic mastered")}
            </span>
          ) : (chapterTopic || isWeak) ? (
            <button
              type="button"
              disabled={launchingNodeId !== null}
              onClick={event => {
                event.preventDefault();
                event.stopPropagation();
                void onStudyNode(chapter.id);
              }}
              className="inline-flex items-center gap-1 rounded border border-primary/30 bg-primary/5 px-1.5 py-0.5 text-[10.5px] font-medium text-primary hover:bg-primary/10 disabled:opacity-50"
            >
              {launchingNodeId === chapter.id ? (
                <Loader2 size={10} className="animate-spin" />
              ) : (
                <GraduationCap size={11} />
              )}
              {chapterTopic
                ? t("Continue Mastery Path ({{mastered}}/{{total}})", {
                    mastered: chapterTopic.mastered,
                    total: chapterTopic.total,
                  })
                : chapter.unresolved > 0
                  ? t("Study mistakes in Mastery Path")
                  : t("Study in Mastery Path")}
            </button>
          ) : null}
          <span className={`rounded-md border px-1.5 py-0.5 text-[11px] font-semibold ${tone.tile}`}>
            {percent(chapter.first_attempt_accuracy)}
          </span>
        </span>
      </summary>
      {chapter.sections.length > 0 && (
        <div className="grid gap-1.5 border-t border-border/60 p-2.5 sm:grid-cols-2">
          {chapter.sections.map(sec => {
            const secTone = masteryTone(sec.first_attempt_accuracy, sec.unresolved);
            const secWeak =
              sec.unresolved > 0 ||
              sec.mistakes > 0 ||
              (sec.first_attempt_accuracy !== null && sec.first_attempt_accuracy < 0.85);
            const secTopic = sec.mastery_topic;
            return (
              <div
                key={sec.id}
                className={`rounded-lg border px-2.5 py-2 text-[11.5px] ${secTone.tile}`}
              >
                <div className="flex items-center justify-between gap-2 font-medium">
                  <span className="truncate">
                    {[sec.number, sec.title].filter(Boolean).join(" ")}
                  </span>
                  <span className="shrink-0 tabular-nums font-semibold">
                    {percent(sec.first_attempt_accuracy)}
                  </span>
                </div>
                <div className="mt-1 flex flex-wrap items-center justify-between gap-1.5 text-[10.5px] opacity-90">
                  <div className="flex flex-wrap items-center gap-x-2">
                    <span>{t("{{count}} questions", { count: sec.total })}</span>
                    {sec.average_retention != null && (
                      <span>· {t("Retention {{percent}}", { percent: percent(sec.average_retention) })}</span>
                    )}
                    {sec.unresolved > 0 && (
                      <span>· {t("{{count}} unresolved", { count: sec.unresolved })}</span>
                    )}
                    {sec.due > 0 && <span>· {t("{{count}} due", { count: sec.due })}</span>}
                  </div>
                  {secTopic?.complete ? (
                    <span className="font-medium text-emerald-700 dark:text-emerald-300">
                      {t("Topic mastered")}
                    </span>
                  ) : (secTopic || secWeak) ? (
                    <button
                      type="button"
                      disabled={launchingNodeId !== null}
                      onClick={() => void onStudyNode(sec.id)}
                      className="inline-flex items-center gap-1 rounded border border-current/25 px-1.5 py-0.5 text-[10px] font-medium hover:bg-black/5 disabled:opacity-50 dark:hover:bg-white/10"
                    >
                      {launchingNodeId === sec.id ? (
                        <Loader2 size={9} className="animate-spin" />
                      ) : (
                        <GraduationCap size={10} />
                      )}
                      {secTopic
                        ? t("Continue Mastery Path ({{mastered}}/{{total}})", {
                            mastered: secTopic.mastered,
                            total: secTopic.total,
                          })
                        : t("Study in Mastery Path")}
                    </button>
                  ) : null}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </details>
  );
}

function ErrorCauseTrendCard({ trend }: { trend: PracticeErrorCauseTrend }) {
  const { t } = useTranslation();
  const [focusedCause, setFocusedCause] = useState<ErrorCause | null>(null);
  const dailySeries = trend.daily.map(day => ({
    date: day.date,
    value: focusedCause ? (day.counts[focusedCause] ?? 0) : day.total,
  }));
  const maxDay = Math.max(1, ...dailySeries.map(d => d.value));

  return (
    <section
      aria-label={t("30-day error-cause trends")}
      className="flex flex-col justify-between rounded-2xl border border-border bg-card p-5"
    >
      <div>
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h3 className="flex items-center gap-2 text-sm font-semibold">
              <AlertTriangle size={15} className="text-amber-600 dark:text-amber-400" />
              {t("30-day error-cause trends")}
            </h3>
            <p className="mt-1 text-xs text-muted-foreground">
              {t("Counted by mistake and review event dates ({{start}} – {{end}})", {
                start: dateLabel(trend.start_date),
                end: dateLabel(trend.end_date),
              })}
            </p>
          </div>
          {focusedCause && (
            <button
              type="button"
              onClick={() => setFocusedCause(null)}
              className="rounded-md border border-border px-2 py-1 text-[11px] hover:bg-muted"
            >
              {t("All error causes")}
            </button>
          )}
        </div>

        <div className="mt-4 space-y-2">
          {trend.causes.map(row => {
            const delta = row.count_30d - row.previous_30d;
            const selected = focusedCause === row.cause;
            const color = CAUSE_COLORS[row.cause];
            return (
              <button
                key={row.cause}
                type="button"
                aria-pressed={selected}
                onClick={() => setFocusedCause(selected ? null : row.cause)}
                className={`block w-full rounded-xl border px-3 py-2 text-left transition ${
                  selected
                    ? "border-primary bg-primary/5"
                    : "border-border/70 bg-background/40 hover:bg-muted/40"
                }`}
              >
                <div className="flex items-center justify-between gap-2 text-xs">
                  <span className="flex items-center gap-2 font-medium">
                    <span
                      className="h-2 w-2 shrink-0 rounded-full"
                      style={{ background: color }}
                    />
                    {t(ERROR_CAUSE_LABELS[row.cause])}
                  </span>
                  <span className="tabular-nums">
                    <span className="font-semibold">{number(row.count_30d)}</span>
                    <span className="ml-1.5 text-muted-foreground">
                      ({Math.round(row.share_30d * 100)}%)
                    </span>
                    <span
                      className={`ml-2 text-[11px] ${
                        delta > 0
                          ? "text-rose-600 dark:text-rose-400"
                          : delta < 0
                            ? "text-emerald-600 dark:text-emerald-400"
                            : "text-muted-foreground"
                      }`}
                    >
                      {delta > 0 ? `+${delta}` : delta === 0 ? "±0" : String(delta)}
                    </span>
                  </span>
                </div>
                <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-muted">
                  <div
                    className="h-full rounded-full transition-all"
                    style={{
                      width: `${Math.round(row.share_30d * 100)}%`,
                      background: color,
                    }}
                  />
                </div>
              </button>
            );
          })}
        </div>

        <div className="mt-4">
          <div className="mb-1.5 flex items-center justify-between text-[11px] text-muted-foreground">
            <span>
              {focusedCause
                ? t(ERROR_CAUSE_LABELS[focusedCause])
                : t("Daily error-cause events (30d)")}
            </span>
            <span className="tabular-nums">
              {t("Total: {{count}}", {
                count: focusedCause
                  ? (trend.causes.find(c => c.cause === focusedCause)?.count_30d ?? 0)
                  : trend.total_events,
              })}
            </span>
          </div>
          <div
            className="flex h-12 items-end gap-[2px] rounded-lg border border-border/60 bg-muted/20 px-2 py-1.5"
            role="img"
            aria-label={t("30-day error-cause event bars")}
          >
            {dailySeries.map(day => {
              const heightPct = day.value > 0 ? Math.max(14, (day.value / maxDay) * 100) : 0;
              const barColor = focusedCause ? CAUSE_COLORS[focusedCause] : "#d97706";
              return (
                <div
                  key={day.date}
                  title={`${day.date}: ${day.value}`}
                  className="flex h-full flex-1 items-end"
                >
                  <div
                    className="w-full rounded-t-sm transition-all"
                    style={{
                      height: `${heightPct}%`,
                      background: day.value > 0 ? barColor : "transparent",
                    }}
                  />
                </div>
              );
            })}
          </div>
        </div>
      </div>

      <p className="mt-3 border-t border-border pt-3 text-[11px] text-muted-foreground">
        {trend.unannotated_events > 0
          ? t(
              "Multi-label mistakes count toward each tagged cause. {{count}} events in the last 30 days had no cause tag.",
              { count: trend.unannotated_events }
            )
          : t(
              "Multi-label mistakes count toward each tagged cause. Delta compares against the preceding 30 days."
            )}
      </p>
    </section>
  );
}

function StubbornTop10Card({
  items,
  onOpenLesson,
}: {
  items: PracticeStubbornQuestion[];
  onOpenLesson: (entryId: number) => void;
}) {
  const { t } = useTranslation();
  return (
    <section
      aria-label={t("Stubborn mistakes Top 10")}
      className="rounded-2xl border border-border bg-card p-5"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="flex items-center gap-2 text-sm font-semibold">
            <Flame size={15} className="text-rose-600 dark:text-rose-400" />
            {t("Stubborn mistakes Top 10")}
          </h3>
          <p className="mt-1 text-xs text-muted-foreground">
            {t("Questions forgotten at least 3 times during spaced-repetition review")}
          </p>
        </div>
        <span className="rounded-lg bg-muted px-2.5 py-1 text-xs font-medium tabular-nums text-muted-foreground">
          {items.length} / 10
        </span>
      </div>

      {items.length > 0 ? (
        <ol className="mt-4 divide-y divide-border">
          {items.map((item, idx) => (
            <li
              key={item.entry_id}
              className="flex flex-col justify-between gap-3 py-3.5 sm:flex-row sm:items-center"
            >
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                  <span className="rounded bg-rose-500/15 px-1.5 py-0.5 font-semibold tabular-nums text-rose-700 dark:text-rose-300">
                    #{idx + 1} · {t("Forgotten {{count}} times", { count: item.lapses })}
                  </span>
                  {item.textbook_section_title && (
                    <span className="rounded bg-muted px-1.5 py-0.5 text-muted-foreground">
                      {item.textbook_section_title}
                    </span>
                  )}
                  {item.error_causes.map(cause => (
                    <span
                      key={cause}
                      className="rounded bg-amber-500/10 px-1.5 py-0.5 text-amber-800 dark:text-amber-300"
                    >
                      {t(ERROR_CAUSE_LABELS[cause])}
                    </span>
                  ))}
                </div>
                <p className="line-clamp-2 text-sm text-foreground">
                  {item.question_preview}
                </p>
              </div>
              <div className="flex shrink-0 flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => onOpenLesson(item.entry_id)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-primary/30 bg-primary/5 px-3 py-1.5 text-xs font-medium text-primary hover:bg-primary/10"
                >
                  <Sparkles size={13} />
                  {t("AI illustrated solution")}
                </button>
                <Link
                  href={practiceRoute(
                    new URLSearchParams({ question: String(item.entry_id) })
                  )}
                  className="inline-flex items-center gap-1 rounded-lg border border-border px-2.5 py-1.5 text-xs font-medium hover:bg-muted"
                >
                  <Play size={12} />
                  {t("Practice")}
                </Link>
              </div>
            </li>
          ))}
        </ol>
      ) : (
        <p className="py-6 text-center text-xs text-muted-foreground">
          {t("No stubborn mistakes with 3 or more review lapses yet.")}
        </p>
      )}
    </section>
  );
}

function DailyChart({
  rows,
  metric,
  color,
  label,
  style,
}: {
  rows: PracticeAnalytics["daily"];
  metric: PracticeMetric;
  color: string;
  label: string;
  style: "line" | "bars";
}) {
  const { t } = useTranslation();
  const id = useId();
  const container = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(600);
  const [selected, setSelected] = useState<string | null>(null);
  useEffect(() => {
    const node = container.current;
    if (!node) return;
    const observer = new ResizeObserver(entries =>
      setWidth(Math.max(240, entries[0].contentRect.width))
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  const index = Math.max(
    0,
    selected ? rows.findIndex(row => row.date === selected) : rows.length - 1
  );
  const maximum = Math.max(1, ...rows.map(row => row[metric]));
  const step = Math.max(1, 10 ** Math.floor(Math.log10(maximum)));
  const top = Math.ceil(maximum / step) * step;
  const left = 32,
    right = width - 12,
    bottom = 156,
    height = 136;
  const unit = (right - left) / rows.length;
  const x = (i: number) => left + (i + 0.5) * unit;
  const y = (value: number) => bottom - (value / top) * height;
  const line = rows.map((row, i) => `${i ? "L" : "M"}${x(i)},${y(row[metric])}`).join(" ");
  const ticks = [...new Set([0, Math.floor(top / 2), top])];
  const dates = [...new Set([0, Math.floor((rows.length - 1) / 2), rows.length - 1])];
  const active = rows[index];
  return (
    <div ref={container}>
      <div className="mb-1 flex min-h-6 items-center justify-between gap-2 text-xs">
        <span className="text-muted-foreground">{dateLabel(active.date)}</span>
        <span className="font-medium tabular-nums">
          {label}
          <span className="ml-2">{number(active[metric])}</span>
        </span>
      </div>
      <div
        tabIndex={0}
        role="group"
        aria-label={t("Daily chart. Use left and right arrows to inspect dates.")}
        className="rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
        onKeyDown={event => {
          if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
            event.preventDefault();
            setSelected(
              rows[
                Math.max(0, Math.min(rows.length - 1, index + (event.key === "ArrowLeft" ? -1 : 1)))
              ].date
            );
          }
        }}
      >
        <svg
          role="img"
          aria-labelledby={`${id}-title`}
          viewBox={`0 0 ${width} 184`}
          className="block h-[184px] w-full overflow-visible"
        >
          <title id={`${id}-title`}>
            {t("{{metric}} by day. Exact values are available in the daily data table.", {
              metric: label,
            })}
          </title>
          {ticks.map(value => (
            <g key={value}>
              <line
                x1={left}
                x2={right}
                y1={y(value)}
                y2={y(value)}
                stroke="currentColor"
                className="text-border"
                strokeDasharray={value ? "3 4" : undefined}
              />
              <text
                x={left - 9}
                y={y(value) + 4}
                textAnchor="end"
                fontSize="10"
                fill="currentColor"
                className="text-muted-foreground"
              >
                {value}
              </text>
            </g>
          ))}
          {style === "line" ? (
            <>
              <path
                d={`${line} L${x(rows.length - 1)},${bottom} L${x(0)},${bottom} Z`}
                fill={color}
                opacity="0.055"
              />
              <path
                d={line}
                fill="none"
                stroke={color}
                strokeWidth="2"
                strokeLinejoin="round"
                strokeLinecap="round"
              />
              {rows.length <= 7 &&
                rows.map((row, i) => (
                  <circle key={row.date} cx={x(i)} cy={y(row[metric])} r="2.5" fill={color} />
                ))}
            </>
          ) : (
            rows.map((row, i) => (
              <rect
                key={row.date}
                x={x(i) - unit * 0.32}
                y={y(row[metric])}
                width={Math.max(1, unit * 0.64)}
                height={bottom - y(row[metric])}
                rx={Math.min(2, unit / 5)}
                fill={color}
                opacity={index === i ? 1 : 0.68}
              />
            ))
          )}
          <line
            x1={x(index)}
            x2={x(index)}
            y1="16"
            y2={bottom}
            stroke={color}
            opacity="0.25"
            strokeDasharray="3 3"
          />
          <circle
            cx={x(index)}
            cy={y(active[metric])}
            r="3.5"
            fill={color}
            stroke="var(--card)"
            strokeWidth="2"
          />
          {dates.map(i => (
            <text
              key={i}
              x={i === 0 ? left : i === rows.length - 1 ? right : x(i)}
              y="178"
              textAnchor={i === 0 ? "start" : i === rows.length - 1 ? "end" : "middle"}
              fontSize="10"
              fill="currentColor"
              className="text-muted-foreground"
            >
              {dateLabel(rows[i].date)}
            </text>
          ))}
          {rows.map((row, i) => (
            <rect
              key={row.date}
              x={left + i * unit}
              y="0"
              width={unit}
              height={bottom}
              fill="transparent"
              onPointerMove={() => setSelected(row.date)}
              onClick={() => setSelected(row.date)}
            >
              <title>{`${row.date}: ${row[metric]}`}</title>
            </rect>
          ))}
        </svg>
      </div>
    </div>
  );
}
