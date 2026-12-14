"use client";

import { useEffect, useState } from "react";
import { BookOpen, Database, FileUp, Loader2, Plus, Trash2, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  deleteCustomCurriculum,
  generateCurriculumFromKb,
  listCurriculumKnowledgeBases,
  saveCustomCurriculum,
  uploadCustomCurriculum,
  type CurriculumKnowledgeBaseOption,
  type TextbookCatalog,
  type TextbookSubject,
} from "@/lib/notebook-api";
import { notify } from "@/lib/notifications";

type ManagerTab = "declarative" | "upload" | "kb";

const SAMPLE_OUTLINE = `1 矩阵与线性方程组
1.1 高斯消元法
1.2 矩阵的秩与线性相关性
2 特征值与特征向量
2.1 特征值与特征多项式
2.2 矩阵相似对角化`;

function formatOutlineFromSubject(subject: TextbookSubject): string {
  if (subject.spec_text?.trim()) return subject.spec_text;
  const multiVol = subject.volumes.length > 1;
  return subject.volumes
    .map(vol => {
      const lines: string[] = [];
      if (multiVol && vol.title) lines.push(`# ${vol.title}`);
      for (const chap of vol.chapters) {
        lines.push(`${chap.number} ${chap.title}`.trim());
        for (const sec of chap.sections) {
          lines.push(`${sec.number} ${sec.title}`.trim());
        }
      }
      return lines.join("\n");
    })
    .join("\n\n");
}

export default function CurriculumManagerDialog({
  catalog,
  onClose,
  onSaved,
}: {
  catalog: TextbookCatalog;
  onClose: () => void;
  onSaved: (selectedNodeId?: string) => Promise<void> | void;
}) {
  const { t } = useTranslation();
  const customSubjects = (catalog.subjects ?? []).filter(item => item.custom);

  const [tab, setTab] = useState<ManagerTab>("declarative");
  const [editingId, setEditingId] = useState<string>("");
  const [title, setTitle] = useState("");
  const [subjectId, setSubjectId] = useState("");
  const [edition, setEdition] = useState("");
  const [kbRef, setKbRef] = useState("");
  const [specText, setSpecText] = useState(SAMPLE_OUTLINE);
  const [previewSubject, setPreviewSubject] = useState<TextbookSubject | null>(null);
  const [knowledgeBases, setKnowledgeBases] = useState<CurriculumKnowledgeBaseOption[]>([]);
  const [selectedKb, setSelectedKb] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    void listCurriculumKnowledgeBases()
      .then(items => {
        if (!active) return;
        setKnowledgeBases(items);
        if (items.length > 0) {
          setSelectedKb(prev => prev || items[0].id);
        }
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, []);

  const selectForEdit = (subject: TextbookSubject) => {
    setEditingId(subject.id);
    setTitle(subject.title);
    setSubjectId(subject.id);
    setEdition(subject.edition);
    setKbRef(subject.kb_ref || "");
    setSpecText(formatOutlineFromSubject(subject));
    setPreviewSubject(subject);
    setTab("declarative");
    setError(null);
  };

  const resetNew = () => {
    setEditingId("");
    setTitle("");
    setSubjectId("");
    setEdition("");
    setKbRef("");
    setSpecText(SAMPLE_OUTLINE);
    setPreviewSubject(null);
    setError(null);
  };

  const applyGeneratedPreview = (subject: TextbookSubject) => {
    setTitle(subject.title);
    if (!editingId) setSubjectId(subject.id);
    setEdition(subject.edition);
    if (subject.kb_ref) setKbRef(subject.kb_ref);
    setSpecText(formatOutlineFromSubject(subject));
    setPreviewSubject(subject);
    setTab("declarative");
  };

  const handleUploadPreview = async (file: File | null) => {
    if (!file) return;
    setBusy(true);
    setError(null);
    try {
      const preview = await uploadCustomCurriculum(file, {
        subject_id: editingId || subjectId.trim() || undefined,
        title: title.trim() || undefined,
        edition: edition.trim() || undefined,
        kb_ref: kbRef || undefined,
        save: false,
      });
      applyGeneratedPreview(preview);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleGenerateFromKb = async (persistDirectly: boolean) => {
    const targetKb = selectedKb || kbRef;
    if (!targetKb) return;
    setBusy(true);
    setError(null);
    try {
      const generated = await generateCurriculumFromKb({
        kb_ref: targetKb,
        subject_id: editingId || subjectId.trim() || undefined,
        title: title.trim() || undefined,
        edition: edition.trim() || undefined,
        save: persistDirectly,
      });
      if (persistDirectly) {
        notify(t("Curriculum saved"));
        await onSaved(generated.id);
        onClose();
      } else {
        applyGeneratedPreview(generated);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleSaveDeclarative = async () => {
    if (!title.trim() || !specText.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const saved = await saveCustomCurriculum({
        title: title.trim(),
        subject_id: editingId || subjectId.trim() || undefined,
        edition: edition.trim() || undefined,
        kb_ref: kbRef || undefined,
        spec_text: specText,
      });
      setPreviewSubject(saved);
      setEditingId(saved.id);
      setSubjectId(saved.id);
      notify(t("Curriculum saved"));
      await onSaved(saved.id);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (id: string) => {
    setBusy(true);
    setError(null);
    try {
      await deleteCustomCurriculum(id);
      if (editingId === id) resetNew();
      notify(t("Curriculum deleted"));
      await onSaved("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-[1px]"
      onMouseDown={event => {
        if (event.target === event.currentTarget && !busy) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={t("Manage curriculum")}
        className="flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-border bg-card shadow-2xl"
      >
        <header className="flex items-center justify-between border-b border-border px-5 py-4">
          <div className="flex items-center gap-2">
            <BookOpen size={17} className="text-primary" />
            <h2 className="text-base font-semibold">{t("Manage curriculum")}</h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            aria-label={t("Close")}
            className="rounded-lg p-1.5 text-muted-foreground hover:bg-muted disabled:opacity-40"
          >
            <X size={16} />
          </button>
        </header>

        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-5">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={resetNew}
              disabled={busy}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium ${
                !editingId
                  ? "border-primary bg-primary/10 text-primary"
                  : "border-border hover:bg-muted"
              }`}
            >
              <Plus size={13} />
              {t("New curriculum")}
            </button>
            {customSubjects.map(subject => (
              <div
                key={subject.id}
                className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs ${
                  editingId === subject.id
                    ? "border-primary bg-primary/10 font-medium text-primary"
                    : "border-border bg-background/60"
                }`}
              >
                <button
                  type="button"
                  onClick={() => selectForEdit(subject)}
                  disabled={busy}
                  className="hover:underline"
                >
                  {subject.title}
                </button>
                <button
                  type="button"
                  onClick={() => void handleDelete(subject.id)}
                  disabled={busy}
                  aria-label={`${t("Delete curriculum")} ${subject.title}`}
                  className="rounded p-0.5 text-muted-foreground hover:bg-red-500/10 hover:text-red-500"
                >
                  <Trash2 size={12} />
                </button>
              </div>
            ))}
          </div>

          <div className="flex flex-wrap gap-1.5 border-b border-border pb-3">
            {(
              [
                ["declarative", t("Declarative outline"), BookOpen],
                ["upload", t("Upload file"), FileUp],
                ["kb", t("From knowledge base"), Database],
              ] as const
            ).map(([key, label, Icon]) => (
              <button
                key={key}
                type="button"
                aria-pressed={tab === key}
                onClick={() => setTab(key)}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium ${
                  tab === key
                    ? "bg-primary text-primary-foreground"
                    : "bg-muted/60 text-muted-foreground hover:text-foreground"
                }`}
              >
                <Icon size={13} />
                {label}
              </button>
            ))}
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-xs">
              <span className="font-medium">{t("Course title")}</span>
              <input
                type="text"
                value={title}
                onChange={e => setTitle(e.target.value)}
                placeholder={t("e.g. Linear Algebra")}
                className="h-9 w-full rounded-lg border border-border bg-background px-3 text-xs"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="font-medium">{t("Course ID (optional)")}</span>
              <input
                type="text"
                value={subjectId}
                disabled={Boolean(editingId)}
                onChange={e => setSubjectId(e.target.value)}
                placeholder={t("e.g. linear-algebra")}
                className="h-9 w-full rounded-lg border border-border bg-background px-3 font-mono text-xs disabled:opacity-60"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="font-medium">{t("Edition / textbook label")}</span>
              <input
                type="text"
                value={edition}
                onChange={e => setEdition(e.target.value)}
                placeholder={t("e.g. 7th Edition")}
                className="h-9 w-full rounded-lg border border-border bg-background px-3 text-xs"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="font-medium">{t("Linked knowledge base (optional)")}</span>
              <select
                value={kbRef}
                onChange={e => setKbRef(e.target.value)}
                className="h-9 w-full rounded-lg border border-border bg-background px-2.5 text-xs"
              >
                <option value="">{t("No linked knowledge base")}</option>
                {knowledgeBases.map(kb => (
                  <option key={kb.id} value={kb.id}>
                    {kb.name}
                    {kb.provenance_label ? ` (${kb.provenance_label})` : ""}
                  </option>
                ))}
              </select>
            </label>
          </div>

          {tab === "declarative" && (
            <div className="space-y-1.5">
              <label htmlFor="curriculum-spec-editor" className="block text-xs font-medium">
                {t("Outline or JSON specification")}
              </label>
              <p className="text-[11px] text-muted-foreground">
                {t(
                  "Use numbered chapters/sections (1 / 1.1), Markdown headings (# / ## / ###), or JSON. Existing chapter and section IDs are preserved across edits.",
                )}
              </p>
              <textarea
                id="curriculum-spec-editor"
                rows={9}
                value={specText}
                onChange={e => setSpecText(e.target.value)}
                className="w-full rounded-xl border border-border bg-background p-3 font-mono text-xs leading-relaxed"
              />
            </div>
          )}

          {tab === "upload" && (
            <div className="rounded-xl border border-dashed border-border bg-background/50 p-5 text-center">
              <FileUp size={22} className="mx-auto text-primary" />
              <p className="mt-2 text-xs font-medium">
                {t("Upload curriculum file (.md, .txt, .json, .csv, .tsv)")}
              </p>
              <input
                type="file"
                aria-label={t("Upload curriculum file (.md, .txt, .json, .csv, .tsv)")}
                accept=".md,.markdown,.txt,.json,.csv,.tsv"
                disabled={busy}
                onChange={e => void handleUploadPreview(e.target.files?.[0] ?? null)}
                className="mt-3 text-xs"
              />
            </div>
          )}

          {tab === "kb" && (
            <div className="space-y-3 rounded-xl border border-border bg-background/50 p-4">
              <label className="block space-y-1 text-xs">
                <span className="font-medium">{t("Select a knowledge base")}</span>
                <select
                  value={selectedKb}
                  onChange={e => setSelectedKb(e.target.value)}
                  className="h-9 w-full rounded-lg border border-border bg-background px-2.5 text-xs"
                >
                  <option value="">{t("Select a knowledge base")}</option>
                  {knowledgeBases.map(kb => (
                    <option key={kb.id} value={kb.id}>
                      {kb.name}
                      {kb.provenance_label ? ` (${kb.provenance_label})` : ""}
                    </option>
                  ))}
                </select>
              </label>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={busy || !selectedKb}
                  onClick={() => void handleGenerateFromKb(false)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-border px-3 py-1.5 text-xs font-medium hover:bg-muted disabled:opacity-40"
                >
                  {busy && <Loader2 size={13} className="animate-spin" />}
                  {t("Preview structure")}
                </button>
                <button
                  type="button"
                  disabled={busy || !selectedKb}
                  onClick={() => void handleGenerateFromKb(true)}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground disabled:opacity-40"
                >
                  {busy && <Loader2 size={13} className="animate-spin" />}
                  {t("Generate from knowledge base")}
                </button>
              </div>
            </div>
          )}

          {previewSubject && (
            <div className="rounded-xl border border-border bg-muted/25 p-3.5 text-xs">
              <div className="mb-2 flex items-center justify-between font-medium">
                <span>
                  {t("Stable ID preview")} · {previewSubject.title} ({previewSubject.id})
                </span>
                <span className="font-mono text-[11px] text-muted-foreground">
                  v{previewSubject.version ?? 1}
                </span>
              </div>
              <ul className="max-h-40 space-y-1.5 overflow-y-auto text-[11.5px]">
                {previewSubject.volumes.flatMap(vol =>
                  vol.chapters.map(chap => (
                    <li key={chap.id}>
                      <div className="flex items-center justify-between gap-2 font-medium">
                        <span>
                          {chap.number} {chap.title}
                        </span>
                        <code className="rounded bg-background px-1.5 py-0.5 text-[10.5px] text-muted-foreground">
                          {chap.id}
                        </code>
                      </div>
                      {chap.sections.length > 0 && (
                        <ul className="ml-3 mt-0.5 space-y-0.5 text-muted-foreground">
                          {chap.sections.map(sec => (
                            <li key={sec.id} className="flex items-center justify-between gap-2">
                              <span>
                                {sec.number} {sec.title}
                              </span>
                              <code className="text-[10px]">{sec.id}</code>
                            </li>
                          ))}
                        </ul>
                      )}
                    </li>
                  )),
                )}
              </ul>
            </div>
          )}

          {error && (
            <div
              role="alert"
              className="rounded-lg border border-red-300 bg-red-50/60 px-3 py-2 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300"
            >
              {error}
            </div>
          )}
        </div>

        <footer className="flex items-center justify-end gap-2 border-t border-border px-5 py-3.5">
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            className="rounded-lg border border-border px-3.5 py-1.5 text-xs font-medium hover:bg-muted disabled:opacity-40"
          >
            {t("Cancel")}
          </button>
          <button
            type="button"
            onClick={() => void handleSaveDeclarative()}
            disabled={busy || !title.trim() || !specText.trim()}
            className="inline-flex items-center gap-1.5 rounded-lg bg-primary px-4 py-1.5 text-xs font-medium text-primary-foreground disabled:opacity-40"
          >
            {busy && <Loader2 size={13} className="animate-spin" />}
            {t("Save curriculum")}
          </button>
        </footer>
      </div>
    </div>
  );
}
