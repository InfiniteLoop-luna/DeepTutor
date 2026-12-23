"use client";

import { useId, useState } from "react";
import { FileText, Image as ImageIcon, Pencil, RotateCcw, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { canRetryPdfImport, type PdfImportSummary } from "@/lib/question-bank-pdf-api";
import Tooltip from "@/shared/ui/Tooltip";

const statuses = {
  imported: { label: "Imported", color: "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300" },
  partial: { label: "Partially imported", color: "bg-amber-500/10 text-amber-800 dark:text-amber-300" },
  draft: { label: "Awaiting import", color: "bg-muted text-foreground" },
  empty: { label: "No questions recognized", color: "bg-amber-500/10 text-amber-800 dark:text-amber-300" },
  processing: { label: "Recognizing questions", color: "bg-primary/10 text-primary" },
  needs_vision: { label: "Vision model needed", color: "bg-amber-500/10 text-amber-800 dark:text-amber-300" },
  deleted: { label: "Deleted", color: "bg-muted text-muted-foreground" },
} as const;
const field = "min-w-0 rounded-lg border border-border bg-background px-3 py-2 text-sm";
const uncategorized = "uncategorized";

function importStatus(document: PdfImportSummary) {
  if (document.deleted_at != null) return "deleted";
  if (document.status !== "draft") return document.status;
  if (document.result?.total) return "partial";
  return document.pending_count === 0 ? "empty" : "draft";
}

function categoryValue(category: string | null) {
  return category ? `category:${category}` : uncategorized;
}

export default function PdfImportLibrary({
  documents,
  busy,
  onOpen,
  onBrowseSource,
  onSaveCategory,
  onRetry,
  onChangeDeleted,
}: {
  documents: PdfImportSummary[];
  busy: boolean;
  onOpen: (id: string) => void;
  onBrowseSource?: (id: string) => void;
  onSaveCategory: (id: string, category: string | null) => Promise<boolean>;
  onRetry: (document: PdfImportSummary) => void;
  onChangeDeleted: (document: PdfImportSummary, deleted: boolean) => void;
}) {
  const { t, i18n } = useTranslation();
  const suggestionsId = useId();
  const categoryInputId = useId();
  const [search, setSearch] = useState("");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [editing, setEditing] = useState<{ id: string; category: string } | null>(null);
  if (!documents.length) {
    return <p className="rounded-lg border border-dashed border-border p-4 text-sm text-muted-foreground">{t("No saved imports yet.")}</p>;
  }

  const showDeleted = statusFilter === "deleted";
  const filteredDocuments = documents.filter(document => (document.deleted_at != null) === showDeleted);
  const categories = [...new Set(filteredDocuments.flatMap(document => document.category ? [document.category] : []))]
    .sort((a, b) => a.localeCompare(b, i18n.language));
  const activeCategory = categoryFilter === uncategorized || categories.some(name => categoryValue(name) === categoryFilter)
    ? categoryFilter
    : "";
  const keyword = search.trim().toLocaleLowerCase();
  const visible = filteredDocuments.filter(document =>
    (!activeCategory || categoryValue(document.category) === activeCategory) &&
    (!statusFilter || importStatus(document) === statusFilter) &&
    (document.photo_filenames?.length ? document.photo_filenames : [document.filename])
      .some(name => name.toLocaleLowerCase().includes(keyword)),
  );
  const dateFormat = new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium", timeStyle: "short" });

  async function saveCategory() {
    if (editing && await onSaveCategory(editing.id, editing.category.trim() || null)) {
      setEditing(null);
    }
  }

  return (
    <div className="space-y-3">
      <div className="grid gap-2 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)]">
        <input
          type="search"
          value={search}
          onChange={event => setSearch(event.target.value)}
          aria-label={t("Search source filenames")}
          placeholder={t("Search source filenames")}
          className={field}
        />
        <select aria-label={t("Filter by source category")} value={activeCategory} onChange={event => setCategoryFilter(event.target.value)} className={field}>
          <option value="">{t("All categories")}</option>
          <option value={uncategorized}>{t("Uncategorized")}</option>
          {categories.map(name => <option key={name} value={categoryValue(name)}>{name}</option>)}
        </select>
        <select aria-label={t("Import status")} value={statusFilter} onChange={event => setStatusFilter(event.target.value)} className={field}>
          <option value="">{t("All statuses")}</option>
          {Object.entries(statuses).map(([status, { label }]) => <option key={status} value={status}>{t(label)}</option>)}
        </select>
      </div>
      <datalist id={suggestionsId}>
        {categories.map(name => <option key={name} value={name} />)}
      </datalist>
      {visible.length ? (
        <ul aria-label={t("Saved imports")} className="divide-y divide-border overflow-hidden rounded-lg border border-border">
          {visible.map(document => {
            const status = statuses[importStatus(document)];
            const uploaded = new Date(document.created_at * 1000);
            const categoryName = document.category ?? t("Uncategorized");
            const deleted = document.deleted_at != null;
            const isEditing = !deleted && editing?.id === document.id;
            const isPhoto = document.source_kind === "photo";
            const SourceIcon = isPhoto ? ImageIcon : FileText;
            // A photo batch is one import with several pages; show every
            // filename instead of only the first one.
            const sourceNames = document.photo_filenames?.length
              ? [...document.photo_filenames]
              : [document.filename];
            const sourceLabel = sourceNames.join(" · ");
            return (
              <li key={document.id} className="space-y-2 px-3 py-3 sm:px-4">
                <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
                  <div className="flex min-w-0 flex-1 items-start gap-2.5">
                    <SourceIcon size={17} className="mt-0.5 shrink-0 text-muted-foreground" aria-hidden="true" />
                    <div className="min-w-0 space-y-1">
                      {deleted ? (
                        <p className="break-all text-sm font-medium" title={sourceLabel}>{sourceLabel}</p>
                      ) : (
                        <button type="button" title={sourceLabel} disabled={busy} onClick={() => onOpen(document.id)} className="break-all text-left text-sm font-medium hover:text-primary hover:underline disabled:opacity-40">
                          {sourceLabel}
                        </button>
                      )}
                      <p className="text-xs text-muted-foreground">
                        <time dateTime={uploaded.toISOString()}>{dateFormat.format(uploaded)}</time>
                        {" · "}{t(isPhoto ? "{{count}} photos" : "{{count}} pages", { count: document.page_count })}
                      </p>
                      {document.result && (
                        <p className="text-xs text-muted-foreground">
                          {document.target === "mistakes"
                            ? t("Added {{created}} mistakes and updated {{updated}} existing questions.", { created: document.result.imported, updated: document.result.updated_mistakes ?? 0 })
                            : t("{{created}} imported · {{duplicates}} skipped as duplicates", { created: document.result.imported, duplicates: document.result.duplicates })}
                        </p>
                      )}
                      {document.status === "draft" && Boolean(document.pending_count) && (
                        <p className="text-xs text-muted-foreground">
                          {t("{{count}} to import", { count: document.pending_count })}
                        </p>
                      )}
                    </div>
                  </div>
                  <span className={`shrink-0 rounded-full px-2.5 py-1 text-xs font-medium ${status.color}`}>{t(status.label)}</span>
                </div>
                {deleted ? (
                  <div className="flex flex-wrap items-center gap-2 sm:pl-7">
                    <span className="text-xs text-muted-foreground">{categoryName}</span>
                    <button type="button" disabled={busy} onClick={() => onChangeDeleted(document, false)} className="rounded-md bg-primary/10 px-2 py-1 text-xs font-medium text-primary hover:bg-primary/15 disabled:opacity-40">
                      {t("Restore")}
                    </button>
                  </div>
                ) : (
                  <div className="flex flex-wrap items-center gap-2 sm:pl-7">
                    {document.status === "draft" && (
                      <button type="button" disabled={busy} onClick={() => onOpen(document.id)} className="rounded-md bg-primary/10 px-2 py-1 text-xs font-medium text-primary hover:bg-primary/15 disabled:opacity-40">
                        {t("Continue review")}
                      </button>
                    )}
                    {canRetryPdfImport(document) && (
                      <button type="button" disabled={busy} onClick={() => onRetry(document)} className="inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs font-medium text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40">
                        <RotateCcw size={12} aria-hidden="true" />
                        {t("Recognize again")}
                      </button>
                    )}
                    <Tooltip label={t("Change source category")} className="min-w-0 max-w-full">
                      <button
                        type="button"
                        aria-label={`${t("Change source category")} (${categoryName})`}
                        aria-expanded={isEditing}
                        disabled={busy}
                        onClick={() => setEditing(isEditing ? null : { id: document.id, category: document.category ?? "" })}
                        className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-border px-2 py-1 text-xs text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40"
                      >
                        <span className="truncate">{categoryName}</span>
                        <Pencil size={12} className="shrink-0" aria-hidden="true" />
                      </button>
                    </Tooltip>
                    {onBrowseSource && Boolean(document.result?.total) && (
                      <button type="button" disabled={busy} onClick={() => onBrowseSource(document.id)} className="rounded-md px-2 py-1 text-xs font-medium text-primary hover:bg-primary/10 disabled:opacity-40">
                        {t("Browse imported questions")}
                      </button>
                    )}
                    {document.status !== "processing" && (
                      <button type="button" disabled={busy} onClick={() => onChangeDeleted(document, true)} className="inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs font-medium text-muted-foreground hover:bg-destructive/10 hover:text-destructive disabled:opacity-40">
                        <Trash2 size={12} aria-hidden="true" />
                        {t("Delete import record")}
                      </button>
                    )}
                  </div>
                )}
                {isEditing && (
                  <form onSubmit={event => { event.preventDefault(); void saveCategory(); }} className="flex flex-wrap items-center gap-2 rounded-lg bg-muted/50 p-2 sm:ml-7">
                    <label htmlFor={categoryInputId} className="sr-only">{t("Source category")}</label>
                    <input
                      id={categoryInputId}
                      list={suggestionsId}
                      autoFocus
                      maxLength={100}
                      value={editing.category}
                      placeholder={t("Uncategorized")}
                      onChange={event => setEditing({ ...editing, category: event.target.value })}
                      disabled={busy}
                      className={`${field} flex-1 basis-40`}
                    />
                    <button type="submit" disabled={busy} className="rounded-md bg-primary px-3 py-2 text-sm font-medium text-primary-foreground disabled:opacity-40">{t("Save")}</button>
                    <button type="button" disabled={busy} onClick={() => setEditing(null)} className="rounded-md px-3 py-2 text-sm hover:bg-muted disabled:opacity-40">{t("Cancel")}</button>
                  </form>
                )}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="rounded-lg border border-dashed border-border p-4 text-sm text-muted-foreground" role="status">{t("No imports match your filters.")}</p>
      )}
    </div>
  );
}
