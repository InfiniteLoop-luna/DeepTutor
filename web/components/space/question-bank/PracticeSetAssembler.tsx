"use client";

import { useEffect, useRef, useState } from "react";
import { ListPlus, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import Modal from "@/components/common/Modal";
import {
  ERROR_CAUSE_LABELS,
  getTextbookCatalog,
  type ErrorCause,
  type TextbookCatalog,
} from "@/lib/notebook-api";
import {
  assemblePracticeSet,
  type PracticeAssembly,
  type PracticeBlueprint,
  type SavedPracticeSet,
} from "@/lib/practice-api";
import { randomUuid } from "@/lib/random-uuid";
import { findTextbookSection } from "./BankCurriculum";

const PRESETS = {
  weekly: "assembly.weekly",
  weakness: "assembly.weakness",
  chapter: "assembly.chapter",
  custom: "Custom",
};
const TYPES: Record<string, string> = {
  single_choice: "Single Choice",
  multi_choice: "Multiple Select",
  fill_blank: "Fill in the Blank",
  short_answer: "Short Answer",
  true_false: "True or False",
  multipart: "Multipart question",
};
const DIFFICULTIES: Record<string, string> = { easy: "Easy", medium: "Medium", hard: "Hard" };
const DEFAULT_COUNTS = { single_choice: 8, multi_choice: 3, fill_blank: 3, short_answer: 3 };
const DEFAULT_WEIGHTS = { easy: 3, medium: 5, hard: 2 };
const INPUT = "min-w-0 w-full rounded-lg border border-border bg-background px-2.5 py-2 text-sm";
const BUTTON =
  "rounded-lg border border-border px-3 py-2 text-sm hover:bg-muted disabled:opacity-50";
const PRIMARY =
  "rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-40";

function SectionSelector({
  ids,
  onChange,
  required,
}: {
  ids: string[];
  onChange: (ids: string[]) => void;
  required: boolean;
}) {
  const { t } = useTranslation();
  const [catalog, setCatalog] = useState<TextbookCatalog | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    getTextbookCatalog().then(
      value => {
        if (active) setCatalog(value);
      },
      err => {
        if (active) setError(err instanceof Error ? err.message : String(err));
      }
    );
    return () => {
      active = false;
    };
  }, [retry]);
  const subjects = catalog?.subjects ?? [{ title: "", volumes: catalog?.volumes ?? [] }];
  return (
    <div className="space-y-1.5">
      <label className="block">
        {t("Textbook section")}{" "}
        {required && <span className="text-muted-foreground">({t("Required")})</span>}
        <select
          aria-label={t("Textbook section")}
          value=""
          disabled={!catalog || ids.length >= 200}
          onChange={event => onChange([...ids, event.target.value])}
          className={`${INPUT} mt-1`}
        >
          <option disabled value="">
            {t(
              !catalog
                ? "Loading…"
                : required || ids.length
                  ? "Target textbook chapter"
                  : "All textbook chapters"
            )}
          </option>
          {subjects.flatMap(subject =>
            subject.volumes.map(volume => (
              <optgroup
                key={volume.id}
                label={subject.title ? `${t(subject.title)} · ${volume.title}` : volume.title}
              >
                {volume.chapters.flatMap(chapter =>
                  [chapter, ...chapter.sections].map(node => (
                    <option key={node.id} value={node.id} disabled={ids.includes(node.id)}>
                      {node.number} {node.title}
                    </option>
                  ))
                )}
              </optgroup>
            ))
          )}
        </select>
      </label>
      {error && (
        <p role="alert" className="text-xs text-destructive">
          {error}{" "}
          <button
            type="button"
            className="underline"
            onClick={() => {
              setError("");
              setRetry(n => n + 1);
            }}
          >
            {t("Retry")}
          </button>
        </p>
      )}
      {!!ids.length && (
        <div className="flex flex-wrap gap-1.5">
          {ids.map(id => {
            const label = findTextbookSection(catalog, id)?.label ?? id;
            return (
              <button
                key={id}
                type="button"
                className="inline-flex items-center gap-1 rounded-md bg-muted px-2 py-1 text-xs"
                aria-label={`${t("Remove")} ${label}`}
                onClick={() => onChange(ids.filter(value => value !== id))}
              >
                {label}
                <X size={12} aria-hidden />
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

function NumberFields({
  labels,
  values,
  onChange,
  max,
}: {
  labels: Record<string, string>;
  values: Record<string, number>;
  onChange: (values: Record<string, number>) => void;
  max: number;
}) {
  const { t } = useTranslation();
  return (
    <div className="grid grid-cols-2 gap-2 sm:flex">
      {Object.entries(labels).map(([key, label]) => (
        <label
          key={key}
          className="flex min-w-0 flex-1 flex-col justify-end gap-1 text-xs text-muted-foreground"
        >
          {t(label)}
          <input
            type="number"
            min={0}
            max={max}
            step={1}
            placeholder="0"
            className={`${INPUT} text-foreground`}
            value={values[key] || ""}
            onChange={e => onChange({ ...values, [key]: Number(e.target.value) })}
          />
        </label>
      ))}
    </div>
  );
}

function AssemblyPreview({ result }: { result: PracticeAssembly }) {
  const { t } = useTranslation();
  function gaps(missing: Record<string, number>, labels: Record<string, string>) {
    return Object.entries(missing)
      .filter(([, n]) => n > 0)
      .map(([key, n]) => (
        <span key={key}>
          {t(labels[key] ?? key)} × {n}
        </span>
      ));
  }
  return (
    <div className="space-y-3">
      <h4 className="font-semibold break-words">{result.name}</h4>
      <div role="status" className="space-y-1">
        {result.id && (
          <p className="text-emerald-700 dark:text-emerald-400">{t("Practice set saved")}</p>
        )}
        <p>{t("assembly.match", { found: result.items.length, requested: result.requested })}</p>
        {result.missing > 0 && (
          <div className="space-y-1 text-amber-800 dark:text-amber-300">
            <p>{t("assembly.missing", { missing: result.missing })}</p>
            <div className="flex flex-wrap gap-3 empty:hidden">
              {gaps(result.missing_types, TYPES)}
            </div>
            <div className="flex flex-wrap gap-3 empty:hidden">
              {gaps(result.missing_difficulties, DIFFICULTIES)}
            </div>
          </div>
        )}
        {result.generated_count > 0 && (
          <p>{t("assembly.generated", { total: result.generated_count })}</p>
        )}
        {result.warnings.map((warning, index) => (
          <p key={index} className="text-sm text-muted-foreground">
            {warning}
          </p>
        ))}
      </div>
      {result.items.length > 0 && (
        <ol className="max-h-[38vh] list-decimal space-y-2 overflow-y-auto rounded-lg border border-border py-3 pl-9 pr-3">
          {result.items.map(item => (
            <li key={item.entry_id} className="break-words">
              <p className="text-xs text-muted-foreground">
                {[
                  TYPES[item.question_type] ?? item.question_type,
                  DIFFICULTIES[item.difficulty] ?? item.difficulty,
                  item.is_variant ? "Variant" : "",
                ]
                  .filter(Boolean)
                  .map(label => t(label))
                  .join(" · ")}
              </p>
              {item.question}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

interface AssemblyActions {
  onSaved: (set: SavedPracticeSet) => void;
  onStart: (ids: number[]) => void;
}

function AssemblyDialog({ onClose, onStart, onSaved }: AssemblyActions & { onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const [preset, setPreset] = useState<PracticeBlueprint["preset"]>("weekly");
  const [name, setName] = useState(t(PRESETS.weekly));
  const [duration, setDuration] = useState("");
  const [sections, setSections] = useState<string[]>([]);
  const [causes, setCauses] = useState<ErrorCause[]>([]);
  const [count, setCount] = useState(10);
  const [counts, setCounts] = useState<Record<string, number> | null>(null);
  const [weights, setWeights] = useState<Record<string, number> | null>(null);
  const [useVariants, setUseVariants] = useState(false);
  const [generate, setGenerate] = useState(false);
  const [result, setResult] = useState<PracticeAssembly | null>(null);
  const [pending, setPending] = useState<"save" | "preview" | null>(null);
  const busy = pending !== null;
  const [error, setError] = useState("");
  const requestId = useRef<string | null>(null);
  const total = counts ? Object.values(counts).reduce((sum, n) => sum + n, 0) : count;
  const valid =
    name.trim() &&
    total >= 1 &&
    total <= 200 &&
    (!weights || Object.values(weights).some(weight => weight > 0)) &&
    (preset !== "chapter" || sections.length) &&
    (preset !== "weakness" || causes.length);

  function changePreset(next: PracticeBlueprint["preset"]) {
    if (!name.trim() || name === t(PRESETS[preset])) setName(t(PRESETS[next]));
    setPreset(next);
    setCounts(next === "chapter" ? DEFAULT_COUNTS : null);
    setWeights(next === "chapter" ? DEFAULT_WEIGHTS : null);
    setCauses([]);
    setSections([]);
  }

  async function assemble(save: boolean, includeVariants = useVariants) {
    if (busy || !valid || result?.id) return;
    setError("");
    setPending(save ? "save" : "preview");
    if (save) requestId.current ??= randomUuid();
    try {
      const blueprint: PracticeBlueprint = {
        preset,
        name: name.trim(),
        section_ids: sections,
        error_causes: causes,
        duration_minutes: duration ? Number(duration) : null,
        ...(counts ? { type_counts: counts } : { count }),
        ...(weights && { difficulty_weights: weights }),
        use_variants: includeVariants || (save && generate),
        generate_variants: save && generate,
      };
      const next = await assemblePracticeSet(
        blueprint,
        save,
        save ? (requestId.current ?? undefined) : undefined,
        i18n.language.startsWith("zh") ? "zh" : "en"
      );
      requestId.current = null;
      setResult(next);
      if (next.id) {
        onSaved({ id: next.id, name: next.name, entry_ids: next.items.map(item => item.entry_id) });
      } else if (!save) {
        setGenerate(false);
        setUseVariants(includeVariants);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setPending(null);
    }
  }

  return (
    <Modal
      isOpen
      width="xl"
      title={t("assembly.title")}
      closeOnBackdrop={false}
      onClose={busy ? () => {} : onClose}
    >
      <form
        className="space-y-4 p-5 text-sm"
        onSubmit={event => {
          event.preventDefault();
          if (!result) void assemble(false);
        }}
      >
        {result ? (
          <>
            <AssemblyPreview result={result} />
            {!result.id && (result.missing > 0 || useVariants) && (
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={useVariants || generate}
                  disabled={busy || generate}
                  onChange={event => void assemble(false, event.target.checked)}
                />
                {t("assembly.variants")}
                {pending === "preview" && <span role="status">{t("Loading preview…")}</span>}
              </label>
            )}
            {!result.id && result.missing > 0 && (
              <label className="flex items-start gap-2">
                <input
                  className="mt-1"
                  type="checkbox"
                  checked={generate}
                  disabled={busy}
                  onChange={event => {
                    setGenerate(event.target.checked);
                    requestId.current = null;
                  }}
                />
                {t("assembly.ai")}
              </label>
            )}
          </>
        ) : (
          <fieldset className="min-w-0 space-y-4" disabled={busy}>
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="flex min-w-0 flex-col gap-1">
                {t("Preset")}
                <select
                  data-autofocus
                  className={INPUT}
                  value={preset}
                  onChange={event =>
                    changePreset(event.target.value as PracticeBlueprint["preset"])
                  }
                >
                  {Object.entries(PRESETS).map(([id, label]) => (
                    <option value={id} key={id}>
                      {t(label)}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex min-w-0 flex-col gap-1">
                {t("Practice set name")}
                <input
                  required
                  maxLength={100}
                  className={INPUT}
                  value={name}
                  onChange={e => setName(e.target.value)}
                />
              </label>
              <SectionSelector
                ids={sections}
                required={preset === "chapter"}
                onChange={setSections}
              />
              <label className="flex min-w-0 flex-col gap-1">
                {t("practiceSet.duration")}
                <input
                  type="number"
                  min={1}
                  max={Number.MAX_SAFE_INTEGER}
                  step={1}
                  placeholder={t("Optional")}
                  className={INPUT}
                  value={duration}
                  onChange={e => setDuration(e.target.value)}
                />
              </label>
            </div>
            <fieldset>
              <legend className="mb-2">
                {t("Error cause")}{" "}
                {preset === "weakness" && (
                  <span className="text-muted-foreground">({t("Required")})</span>
                )}
              </legend>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                {(Object.keys(ERROR_CAUSE_LABELS) as ErrorCause[]).map(cause => (
                  <label key={cause} className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      checked={causes.includes(cause)}
                      onChange={e =>
                        setCauses(
                          e.target.checked
                            ? [...causes, cause]
                            : causes.filter(item => item !== cause)
                        )
                      }
                    />
                    {t(ERROR_CAUSE_LABELS[cause])}
                  </label>
                ))}
              </div>
            </fieldset>
            <div className="space-y-3 border-t border-border pt-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={!!counts}
                    onChange={e => setCounts(e.target.checked ? DEFAULT_COUNTS : null)}
                  />
                  {t("assembly.byType")}
                </label>
                <label className="flex items-center gap-2">
                  {t("assembly.count")}
                  {counts ? (
                    <span className={total > 200 || !total ? "text-destructive" : ""}>
                      {total} / 200
                    </span>
                  ) : (
                    <input
                      type="number"
                      min={1}
                      max={200}
                      step={1}
                      required
                      className={`${INPUT} max-w-24`}
                      value={count || ""}
                      onChange={e => setCount(Number(e.target.value))}
                    />
                  )}
                </label>
              </div>
              {counts && (
                <NumberFields labels={TYPES} values={counts} onChange={setCounts} max={200} />
              )}
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={!!weights}
                  onChange={e => setWeights(e.target.checked ? DEFAULT_WEIGHTS : null)}
                />
                {t("assembly.weights")}
              </label>
              {weights && (
                <NumberFields
                  labels={DIFFICULTIES}
                  values={weights}
                  onChange={setWeights}
                  max={1000}
                />
              )}
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={useVariants}
                  onChange={e => setUseVariants(e.target.checked)}
                />
                {t("assembly.variants")}
              </label>
            </div>
          </fieldset>
        )}
        {error && (
          <p role="alert" className="text-destructive">
            {error}
          </p>
        )}
        <div className="flex flex-wrap justify-end gap-2 border-t border-border pt-4">
          {result && !result.id ? (
            <button
              type="button"
              className={BUTTON}
              disabled={busy}
              onClick={() => {
                setResult(null);
                setError("");
                setGenerate(false);
                requestId.current = null;
              }}
            >
              {t("Back")}
            </button>
          ) : (
            <button type="button" className={BUTTON} disabled={busy} onClick={onClose}>
              {t(result ? "Close" : "Cancel")}
            </button>
          )}
          {result?.id ? (
            <button
              type="button"
              className={PRIMARY}
              onClick={() => onStart(result.items.map(item => item.entry_id))}
            >
              {t("Start practice set")}
            </button>
          ) : result ? (
            <button
              type="button"
              className={PRIMARY}
              disabled={busy || (!result.items.length && !generate)}
              onClick={() => void assemble(true)}
            >
              {t(pending === "save" ? "Saving…" : "Save practice set")}
            </button>
          ) : (
            <button type="submit" className={PRIMARY} disabled={busy || !valid}>
              {t(busy ? "Loading preview…" : "Preview")}
            </button>
          )}
        </div>
      </form>
    </Modal>
  );
}

export default function PracticeSetAssembler({
  onStart,
  onSaved,
  disabled,
}: AssemblyActions & { disabled: boolean }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        disabled={disabled}
        className={`${BUTTON} mb-4 inline-flex items-center gap-2`}
        onClick={() => setOpen(true)}
      >
        <ListPlus size={16} aria-hidden /> {t("assembly.title")}
      </button>
      {open && (
        <AssemblyDialog onClose={() => setOpen(false)} onStart={onStart} onSaved={onSaved} />
      )}
    </>
  );
}
