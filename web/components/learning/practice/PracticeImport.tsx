"use client";

import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Download, FileSpreadsheet, Loader2, X } from "lucide-react";
import {
  commitPracticeImport,
  downloadPracticeTemplate,
  previewPracticeImport,
  type ImportDedupAction,
  type ImportPreview,
} from "@/lib/practice-api";

export function PracticeImport({
  onClose,
  onImported,
  initialTarget,
}: {
  onClose: () => void;
  onImported: (message: string) => void;
  initialTarget: "bank" | "mistakes";
}) {
  const { t } = useTranslation();
  const [target, setTarget] = useState(initialTarget);
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [resolutions, setResolutions] = useState<Record<string, ImportDedupAction>>({});
  const [filename, setFilename] = useState("");
  const [skipInvalid, setSkipInvalid] = useState(false);
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const [error, setError] = useState("");
  async function select(file?: File) {
    if (!file || pending.current) return;
    pending.current = true;
    setBusy(true);
    setError("");
    setPreview(null);
    setResolutions({});
    setSkipInvalid(false);
    setFilename(file.name);
    try {
      setPreview(await previewPracticeImport(file, target));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }
  async function commit() {
    if (!preview?.token || (preview.errors.length && !skipInvalid) || pending.current) return;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      const result = Object.keys(resolutions).length
        ? await commitPracticeImport(preview.token, resolutions)
        : await commitPracticeImport(preview.token);
      if (result.skipped_invalid) {
        onImported(
          t("Imported {{created}}. Skipped {{duplicates}} as duplicates and {{skipped_invalid}} as invalid.", result),
        );
      } else if (result.updated_mistakes !== undefined) {
        onImported(
          t("Added {{created}} mistakes and updated {{updated}} existing questions.", {
            created: result.created,
            updated: result.updated_mistakes,
          }),
        );
      } else {
        onImported(t("Imported {{created}} questions; skipped {{duplicates}} duplicates.", result));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }
  return (
    <section
      aria-labelledby="practice-import-title"
      className="mb-6 rounded-2xl border border-border bg-card p-5 sm:p-6"
    >
      <div className="flex items-center justify-between gap-3">
        <h2 id="practice-import-title" className="flex items-center gap-2 text-base font-semibold">
          <FileSpreadsheet size={18} />
          {t("Import questions")}
        </h2>
        <button
          type="button"
          onClick={onClose}
          disabled={busy}
          aria-label={t("Close import")}
          className="rounded-lg p-2 hover:bg-muted disabled:opacity-50"
        >
          <X size={17} />
        </button>
      </div>
      <p className="mt-2 text-sm leading-relaxed text-muted-foreground">
        {t(
          "Import XLSX, CSV, TSV or JSON, or split a numbered PDF, Word (.docx) or Markdown exam. Up to 500 questions and 5 MB.",
        )}
      </p>
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2 text-sm">
          {t("Import into")}
          <select
            value={target}
            disabled={busy}
            onChange={event => {
              setTarget(event.target.value as typeof target);
              setPreview(null);
              setResolutions({});
              setFilename("");
              setError("");
              setSkipInvalid(false);
            }}
            className="rounded-lg border border-border bg-background p-2"
          >
            <option value="bank">{t("Question Bank")}</option>
            <option value="mistakes">{t("Mistakes")}</option>
          </select>
        </label>
        {(["xlsx", "csv", "json"] as const).map(format => (
          <button
            key={format}
            type="button"
            onClick={() => {
              void downloadPracticeTemplate(format).catch(err => setError(String(err)));
            }}
            className="inline-flex items-center gap-1.5 rounded-lg border border-border px-3 py-2 text-xs hover:bg-muted"
          >
            <Download size={14} />
            {t("Download {{format}} template", { format: format === "json" ? "JSON · " + t("Multipart question") : format.toUpperCase() })}
          </button>
        ))}
      </div>
      <label className="mt-4 block rounded-xl border border-dashed border-border bg-muted/20 p-5 text-sm">
        <span className="mb-2 block font-medium">{t("Choose a question file")}</span>
        <input
          key={target}
          type="file"
          accept=".xlsx,.csv,.tsv,.json,.pdf,.docx,.md,.markdown"
          disabled={busy}
          onChange={event => {
            void select(event.target.files?.[0]);
            event.target.value = "";
          }}
          className="block w-full text-sm file:mr-3 file:rounded-lg file:border-0 file:bg-primary/10 file:px-3 file:py-2 file:text-primary"
        />
        <span className="mt-2 block text-xs text-muted-foreground">
          {t(
            "Tables need a question and answer. Start each exam question on a new line with 1., 2., etc. Scanned PDFs need OCR first.",
          )}
        </span>
      </label>
      {busy && (
        <p role="status" className="mt-3 flex items-center gap-2 text-sm">
          <Loader2 size={16} className="animate-spin" />
          {t("Processing…")}
        </p>
      )}
      {error && (
        <p role="alert" className="mt-3 text-sm text-destructive">
          {error}
        </p>
      )}
      {preview && (
        <div className="mt-4 space-y-3">
          <p className="break-all text-sm font-medium">
            {filename} ·{" "}
            {preview.exam
              ? t("{{valid}} of {{total}} questions recognized", { valid: preview.valid, total: preview.total })
              : t("{{valid}} of {{total}} rows are valid", { valid: preview.valid, total: preview.total })}
          </p>
          {!!preview.missing_answers && (
            <p className="text-sm text-muted-foreground">
              {t("Questions without an answer key ({{count}}). You can add answers after import.", {
                count: preview.missing_answers,
              })}
            </p>
          )}
          {preview.errors.length > 0 && (
            <div
              role="alert"
              className="max-h-40 overflow-auto rounded-lg bg-destructive/5 p-3 text-sm text-destructive"
            >
              <p className="mb-2 font-medium">
                {preview.token
                  ? t("Review these errors before importing.")
                  : t("Nothing has been imported. Fix these rows and select the file again.")}
              </p>
              {preview.errors.map(error => (
                <p key={error.row}>
                  {preview.exam
                    ? t("Question {{n}}", { n: error.row })
                    : t("Row {{row}}", { row: error.row })} · {error.message}
                </p>
              ))}
            </div>
          )}
          {preview.errors.length > 0 && preview.token && (
            <label className="flex items-center gap-2 text-sm font-medium">
              <input
                type="checkbox"
                disabled={busy}
                checked={skipInvalid}
                onChange={event => setSkipInvalid(event.target.checked)}
                className="h-4 w-4 accent-primary"
              />
              {t("Skip invalid entries ({{invalid}}) and import valid questions ({{valid}})", {
                invalid: preview.errors.length,
                valid: preview.valid,
              })}
            </label>
          )}
          {preview.dedup_matches && preview.dedup_matches.length > 0 && (
            <div className="space-y-2.5 rounded-xl border border-amber-300/60 bg-amber-50/40 p-3.5 dark:border-amber-900/60 dark:bg-amber-950/20">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs font-semibold text-amber-900 dark:text-amber-200">
                  {t("{{count}} matched or similar questions detected", {
                    count: preview.dedup_matches.length,
                  })}
                </p>
                <span className="text-[11px] text-muted-foreground">
                  {t("Choose whether to merge as a mistake attempt or save as a variant.")}
                </span>
              </div>
              <ul className="divide-y divide-border/60 rounded-lg border border-border bg-card px-3">
                {preview.dedup_matches.map(item => {
                  const selectedAction =
                    resolutions[String(item.index)] ?? item.dedup_action;
                  return (
                    <li key={item.index} className="space-y-1.5 py-2.5 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-medium text-foreground">
                          {item.match.match_kind === "exact"
                            ? t("Same question found in bank (#{{id}})", {
                                id: item.match.entry_id,
                              })
                            : t("Similar question found in bank (#{{id}} · {{percent}}%)", {
                                id: item.match.entry_id,
                                percent: Math.round(item.match.similarity * 100),
                              })}
                        </span>
                        <select
                          aria-label={t("Duplicate handling")}
                          value={selectedAction}
                          disabled={busy}
                          onChange={event =>
                            setResolutions(current => ({
                              ...current,
                              [String(item.index)]: event.target
                                .value as ImportDedupAction,
                            }))
                          }
                          className="rounded-md border border-border bg-background px-2 py-1 text-xs"
                        >
                          <option value="merge_mistake">
                            {t("Merge as new mistake attempt")}
                          </option>
                          <option value="save_as_variant">
                            {t("Save as variant")}
                          </option>
                          <option value="merge_existing">
                            {t("Merge into existing question")}
                          </option>
                          <option value="save_new">
                            {t("Save as separate new question")}
                          </option>
                        </select>
                      </div>
                      <p className="line-clamp-1 text-foreground">{item.question}</p>
                      <p className="line-clamp-1 text-muted-foreground">
                        {t("Matched #{{id}}: {{preview}}", {
                          id: item.match.entry_id,
                          preview: item.match.question_preview,
                        })}
                      </p>
                    </li>
                  );
                })}
              </ul>
            </div>
          )}
          {preview.samples.length > 0 && (
            <ol className="max-h-80 divide-y divide-border overflow-auto rounded-lg border border-border px-3">
              {preview.samples.map((question, index) => (
                <li key={index} className="py-3 text-sm">
                  <p className="whitespace-pre-wrap break-words">{question.question}</p>
                  {preview.exam && Object.entries(question.options ?? {}).map(([key, value]) => (
                    <p key={key} className="mt-1 break-words text-xs">{key}. {value}</p>
                  ))}
                  <p className="mt-1 break-words text-xs text-muted-foreground">
                    {t("Correct answer")} · {question.correct_answer || "—"}
                    {question.tags.length ? ` · ${question.tags.join(" / ")}` : ""}
                  </p>
                </li>
              ))}
            </ol>
          )}
          <p className="text-xs text-muted-foreground">
            {t(
              "Existing questions are kept. Identical imports are skipped and their tags are combined.",
            )}
          </p>
          <button
            type="button"
            disabled={busy || !preview.token || (preview.errors.length > 0 && !skipInvalid)}
            onClick={() => void commit()}
            className="rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-40"
          >
            {t("Confirm import")}
          </button>
        </div>
      )}
    </section>
  );
}
