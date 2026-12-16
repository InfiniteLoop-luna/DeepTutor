"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useTranslation } from "react-i18next";
import {
  BookOpenCheck,
  Check,
  ChevronDown,
  ChevronRight,
  CopyPlus,
  Download,
  ExternalLink,
  Eye,
  FileUp,
  FolderPlus,
  Layers,
  Loader2,
  Maximize2,
  MessageSquarePlus,
  Minimize2,
  Monitor,
  Pencil,
  Printer,
  Search,
  Smartphone,
  Sparkles,
  Star,
  Trash2,
  Wand2,
  X,
} from "lucide-react";
import SpaceSectionHeader from "@/components/space/SpaceSectionHeader";
import { WorkbenchTextbookDetails, WorkbenchTextbookTree } from "@/components/space/WorkbenchTextbooks";
import Tooltip from "@/shared/ui/Tooltip";
import { getLocale, type Language } from "@/lib/datetime";
import { setPendingPrompt } from "@/lib/pending-prompt";
import { scopedUrl } from "@/lib/workspace-scope";
import {
  createWorkbench,
  createWorkbenchCategory,
  deleteWorkbench,
  deleteWorkbenchCategory,
  getWorkbench,
  getWorkbenchTaxonomy,
  listWorkbenchTextbooks,
  listWorkbenches,
  renameWorkbenchCategory,
  updateWorkbench,
  workbenchDownloadUrl,
  workbenchPreviewUrl,
  workbenchTextbookPdfUrl,
  type LocalizedLabel,
  type WorkbenchDetail,
  type WorkbenchItem,
  type WorkbenchTaxonomy,
  type WorkbenchTextbook,
  type WorkbenchTextbookWorkbench,
  type WorkbenchTextbookTopic,
} from "@/lib/workbenches-api";

const ACCENT_STYLES: Record<string, { badge: string; dot: string }> = {
  blue: {
    badge: "bg-blue-500/10 text-blue-600 dark:text-blue-400 border-blue-500/20",
    dot: "bg-blue-500",
  },
  indigo: {
    badge: "bg-indigo-500/10 text-indigo-600 dark:text-indigo-400 border-indigo-500/20",
    dot: "bg-indigo-500",
  },
  emerald: {
    badge: "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20",
    dot: "bg-emerald-500",
  },
  green: {
    badge: "bg-green-500/10 text-green-600 dark:text-green-400 border-green-500/20",
    dot: "bg-green-500",
  },
  amber: {
    badge: "bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/20",
    dot: "bg-amber-500",
  },
  sky: {
    badge: "bg-sky-500/10 text-sky-600 dark:text-sky-400 border-sky-500/20",
    dot: "bg-sky-500",
  },
  orange: {
    badge: "bg-orange-500/10 text-orange-600 dark:text-orange-400 border-orange-500/20",
    dot: "bg-orange-500",
  },
  teal: {
    badge: "bg-teal-500/10 text-teal-600 dark:text-teal-400 border-teal-500/20",
    dot: "bg-teal-500",
  },
  rose: {
    badge: "bg-rose-500/10 text-rose-600 dark:text-rose-400 border-rose-500/20",
    dot: "bg-rose-500",
  },
  violet: {
    badge: "bg-violet-500/10 text-violet-600 dark:text-violet-400 border-violet-500/20",
    dot: "bg-violet-500",
  },
  slate: {
    badge: "bg-slate-500/10 text-slate-600 dark:text-slate-400 border-slate-500/20",
    dot: "bg-slate-500",
  },
};

interface EditorState {
  id: string;
  title: string;
  subject: string;
  category: string;
  stage: string;
  textbookSectionId: string;
  summary: string;
  tagsInput: string;
  saving: boolean;
  error: string | null;
}

interface ViewerState {
  id: string;
  item: WorkbenchItem;
  detail: WorkbenchDetail | null;
  loading: boolean;
  error: string | null;
  viewport: "desktop" | "mobile";
  fullscreen: boolean;
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatWorkbenchTime(epochSeconds: number, lang: string): string {
  if (!epochSeconds) return "";
  try {
    return new Intl.DateTimeFormat(getLocale((lang || "en") as Language), {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }).format(new Date(epochSeconds * 1000));
  } catch {
    return "";
  }
}

export default function WorkbenchesSection() {
  const { t, i18n } = useTranslation();
  const router = useRouter();
  const isZh = (i18n.language || "zh").toLowerCase().startsWith("zh");

  const renderLabel = useCallback(
    (node: LocalizedLabel) => (isZh ? node.zh : t(node.en)),
    [isZh, t],
  );

  const [taxonomy, setTaxonomy] = useState<WorkbenchTaxonomy | null>(null);
  const [textbooks, setTextbooks] = useState<WorkbenchTextbook[]>([]);
  const [items, setItems] = useState<WorkbenchItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [selectedSubject, setSelectedSubject] = useState<string>("");
  const [selectedCategory, setSelectedCategory] = useState<string>("");
  const [selectedTextbookSectionId, setSelectedTextbookSectionId] = useState("");
  const [selectedStage, setSelectedStage] = useState<string>("");
  const [selectedTag, setSelectedTag] = useState<string>("");
  const [starredOnly, setStarredOnly] = useState<boolean>(false);
  const [searchQuery, setSearchQuery] = useState<string>("");

  const [addingCategoryFor, setAddingCategoryFor] = useState<string | null>(null);
  const [newCategoryName, setNewCategoryName] = useState("");
  const [renamingCat, setRenamingCat] = useState<{
    subject: string;
    oldName: string;
    newName: string;
  } | null>(null);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const listRequest = useRef(0);
  const [uploading, setUploading] = useState(false);
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [viewer, setViewer] = useState<ViewerState | null>(null);

  const stageLabelMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const st of taxonomy?.stages ?? []) {
      map.set(st.id, renderLabel(st));
    }
    return map;
  }, [taxonomy, renderLabel]);

  const activeSubjectNode = useMemo(
    () => (taxonomy?.subjects ?? []).find((s) => s.id === selectedSubject) ?? null,
    [taxonomy, selectedSubject],
  );

  const textbookTopics = useMemo(() => {
    const topics = new Map<string, WorkbenchTextbookTopic>();
    for (const catalog of textbooks) {
      for (const volume of catalog.volumes) {
        for (const chapter of volume.chapters) {
          for (const section of chapter.sections) {
            topics.set(section.id, { catalog, volume, chapter, section });
          }
        }
      }
    }
    return topics;
  }, [textbooks]);
  const textbookWorkbenchesBySection = useMemo(() => {
    const grouped = new Map<string, WorkbenchTextbookWorkbench[]>();
    for (const workbench of taxonomy?.textbook_workbenches ?? []) {
      const linked = grouped.get(workbench.section_id) ?? [];
      linked.push(workbench);
      grouped.set(workbench.section_id, linked);
    }
    return grouped;
  }, [taxonomy]);
  const selectedTextbookTopic = textbookTopics.get(selectedTextbookSectionId);
  const hasTextbooksForSubject = textbooks.some((book) => book.subject === selectedSubject);
  const textbookSubjectLabel = (id: string) => {
    const node = taxonomy?.subjects.find((item) => item.id === id);
    return node ? renderLabel(node) : t(id === "physics" ? "Physics" : id === "chemistry" ? "Chemistry" : id);
  };

  useEffect(() => {
    const controller = new AbortController();
    void listWorkbenchTextbooks(controller.signal).then(setTextbooks).catch(() => {
      if (!controller.signal.aborted) setTextbooks([]);
    });
    return () => controller.abort();
  }, []);

  const refreshAll = useCallback(
    async (force = true) => {
      const request = ++listRequest.current;
      setLoading(true);
      setErrorMsg(null);
      try {
        const [tax, list] = await Promise.all([
          getWorkbenchTaxonomy({ force }),
          listWorkbenches({
            subject: selectedSubject,
            category: selectedCategory,
            textbook_section_id: selectedTextbookSectionId,
            stage: selectedStage,
            tag: selectedTag,
            q: searchQuery.trim(),
            starred_only: starredOnly,
            limit: 200,
            force,
          }),
        ]);
        if (request !== listRequest.current) return;
        setTaxonomy(tax);
        setItems(list.items);
      } catch (err) {
        if (request === listRequest.current) {
          setErrorMsg(err instanceof Error ? err.message : String(err));
        }
      } finally {
        if (request === listRequest.current) setLoading(false);
      }
    },
    [
      selectedSubject,
      selectedCategory,
      selectedTextbookSectionId,
      selectedStage,
      selectedTag,
      searchQuery,
      starredOnly,
    ],
  );

  useEffect(() => {
    void refreshAll(true);
  }, [refreshAll]);

  const jumpToChatWithPrompt = useCallback(
    (prompt: string) => {
      setPendingPrompt(prompt);
      router.push(scopedUrl("/chat"));
    },
    [router],
  );

  const handleGenerateNewWithAI = useCallback(() => {
    if (hasTextbooksForSubject) {
      document.querySelector<HTMLElement>("#workbench-textbook-tree summary")?.focus();
      return;
    }
    const defaultTopic = t("High School Math - Trigonometric Functions");
    const subjHint = activeSubjectNode
      ? `${renderLabel(activeSubjectNode)}${selectedCategory && selectedCategory !== "__uncategorized__" ? ` - ${selectedCategory}` : ""}`
      : defaultTopic;
    jumpToChatWithPrompt(
      t('Generate an HTML study workbench for "{{topic}}"', { topic: subjHint }),
    );
  }, [activeSubjectNode, hasTextbooksForSubject, renderLabel, selectedCategory, t, jumpToChatWithPrompt]);

  function handleGenerateFromTextbook({ catalog, volume, chapter, section }: WorkbenchTextbookTopic) {
    const subject = textbookSubjectLabel(catalog.subject);
    const source = `${catalog.edition} · ${subject} · ${volume.title} · ${chapter.title} · ${section.title}`;
    const pages = section.printed_page === section.printed_end_page
      ? String(section.printed_page) : `${section.printed_page}–${section.printed_end_page}`;
    const read = `study_workbench(action="textbook", textbook_section_id="${section.id}")`;
    jumpToChatWithPrompt(
      t("Textbook workbench prompt", {
        subject,
        topic: section.title,
        source,
        pages,
        read,
        sectionId: section.id,
      }),
    );
  }

  const handleIterateWorkbench = useCallback(
    (item: WorkbenchItem) => {
      jumpToChatWithPrompt(
        t(
          'Please call study_workbench (action="get", workbench_id="{{id}}") to read "{{title}}" and update it as follows (keep the single-file offline 3-tab structure): ',
          { id: item.id, title: item.title },
        ),
      );
    },
    [t, jumpToChatWithPrompt],
  );

  const handleSiblingTopic = useCallback(
    (item: WorkbenchItem) => {
      const subjText = `${renderLabel(item.subject_label)}${item.category ? ` · ${item.category}` : ""}`;
      jumpToChatWithPrompt(
        t(
          'Following the style of "{{title}}" under {{subject}}, use html-study-workbench to create a new study workbench on: ',
          { title: item.title, subject: subjText },
        ),
      );
    },
    [renderLabel, t, jumpToChatWithPrompt],
  );

  const handleGenerateQuiz = useCallback(
    (item: WorkbenchItem) => {
      jumpToChatWithPrompt(
        t(
          'Please read study workbench "{{id}}" ("{{title}}") via study_workbench and generate a targeted practice quiz covering its core concepts and common pitfalls.',
          { id: item.id, title: item.title },
        ),
      );
    },
    [t, jumpToChatWithPrompt],
  );

  const handleUploadFiles = useCallback(
    async (files: FileList | null) => {
      if (!files || files.length === 0) return;
      setUploading(true);
      setErrorMsg(null);
      let count = 0;
      try {
        for (const file of Array.from(files)) {
          const html = await file.text();
          const fallbackTitle = file.name.replace(/\.(html|htm)$/i, "");
          await createWorkbench({
            html,
            title: fallbackTitle,
            subject: selectedSubject || "",
            category:
              selectedCategory && selectedCategory !== "__uncategorized__"
                ? selectedCategory
                : "",
            stage: selectedStage || "",
          });
          count += 1;
        }
        setNotice(
          t("Imported and classified {{count}} HTML study workbenches", { count }),
        );
        if (selectedTextbookSectionId) setSelectedTextbookSectionId("");
        else await refreshAll(true);
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : String(err));
      } finally {
        setUploading(false);
        if (fileInputRef.current) fileInputRef.current.value = "";
      }
    },
    [selectedSubject, selectedCategory, selectedStage, selectedTextbookSectionId, t, refreshAll],
  );

  const handleToggleStar = useCallback(async (item: WorkbenchItem) => {
    try {
      const updated = await updateWorkbench(item.id, { starred: !item.starred });
      setItems((prev) => prev.map((row) => (row.id === item.id ? updated : row)));
      const tax = await getWorkbenchTaxonomy({ force: true });
      setTaxonomy(tax);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    }
  }, []);

  const handleDelete = useCallback(
    async (item: WorkbenchItem) => {
      if (
        !window.confirm(
          t('Delete "{{title}}"? This cannot be undone.', { title: item.title }),
        )
      ) {
        return;
      }
      try {
        await deleteWorkbench(item.id);
        if (viewer?.id === item.id) setViewer(null);
        await refreshAll(true);
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : String(err));
      }
    },
    [t, refreshAll, viewer?.id],
  );

  const openEditor = useCallback((item: WorkbenchItem) => {
    setEditor({
      id: item.id,
      title: item.title,
      subject: item.subject,
      category: item.category,
      stage: item.stage,
      textbookSectionId: item.textbook_section_id,
      summary: item.summary,
      tagsInput: item.tags.join(", "),
      saving: false,
      error: null,
    });
  }, []);

  const handleSaveEditor = useCallback(async () => {
    if (!editor) return;
    if (!editor.title.trim()) {
      setEditor({ ...editor, error: t("Title is required") });
      return;
    }
    setEditor({ ...editor, saving: true, error: null });
    try {
      const tags = editor.tagsInput
        .split(/[,，、]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      await updateWorkbench(editor.id, {
        title: editor.title.trim(),
        subject: editor.subject,
        category: editor.category.trim(),
        stage: editor.stage,
        summary: editor.summary.trim(),
        tags,
        textbook_section_id: editor.textbookSectionId,
      });
      setEditor(null);
      await refreshAll(true);
    } catch (err) {
      setEditor((prev) =>
        prev
          ? {
              ...prev,
              saving: false,
              error: err instanceof Error ? err.message : String(err),
            }
          : null,
      );
    }
  }, [editor, t, refreshAll]);

  const openViewer = useCallback(async (item: WorkbenchItem) => {
    setViewer({
      id: item.id,
      item,
      detail: null,
      loading: true,
      error: null,
      viewport: "desktop",
      fullscreen: false,
    });
    try {
      const detail = await getWorkbench(item.id);
      setViewer((prev) =>
        prev && prev.id === item.id ? { ...prev, detail, loading: false } : prev,
      );
    } catch (err) {
      setViewer((prev) =>
        prev && prev.id === item.id
          ? {
              ...prev,
              loading: false,
              error: err instanceof Error ? err.message : String(err),
            }
          : prev,
      );
    }
  }, []);

  const openTextbookWorkbench = useCallback(
    async (workbench: WorkbenchTextbookWorkbench) => {
      setStarredOnly(false);
      setSelectedSubject(workbench.subject);
      setSelectedCategory("");
      setSelectedTextbookSectionId(workbench.section_id);
      try {
        const detail = await getWorkbench(workbench.id);
        setViewer({
          id: workbench.id,
          item: detail,
          detail,
          loading: false,
          error: null,
          viewport: "desktop",
          fullscreen: false,
        });
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : String(err));
      }
    },
    [],
  );

  const handlePrintViewer = useCallback(() => {
    if (!viewer) return;
    try {
      const win = iframeRef.current?.contentWindow;
      if (win) {
        win.focus();
        win.print();
        return;
      }
    } catch {
      // Fallback to standalone preview tab
    }
    window.open(workbenchPreviewUrl(viewer.id), "_blank", "noopener,noreferrer");
  }, [viewer]);

  const handleCreateCategory = useCallback(
    async (subject: string) => {
      const clean = newCategoryName.trim();
      if (!clean) {
        setAddingCategoryFor(null);
        return;
      }
      try {
        await createWorkbenchCategory(subject, clean);
        setNewCategoryName("");
        setAddingCategoryFor(null);
        setSelectedSubject(subject);
        setSelectedCategory(clean);
        await refreshAll(true);
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : String(err));
      }
    },
    [newCategoryName, refreshAll],
  );

  const handleCommitRenameCategory = useCallback(async () => {
    if (!renamingCat) return;
    const next = renamingCat.newName.trim();
    if (!next || next === renamingCat.oldName) {
      setRenamingCat(null);
      return;
    }
    try {
      await renameWorkbenchCategory(
        renamingCat.subject,
        renamingCat.oldName,
        next,
      );
      if (
        selectedSubject === renamingCat.subject &&
        selectedCategory === renamingCat.oldName
      ) {
        setSelectedCategory(next);
      }
      setRenamingCat(null);
      await refreshAll(true);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    }
  }, [renamingCat, selectedSubject, selectedCategory, refreshAll]);

  const handleDeleteCategory = useCallback(
    async (subject: string, name: string) => {
      if (
        !window.confirm(
          t(
            'Remove sub-topic "{{name}}"? Workbenches inside it will remain in the library.',
            { name },
          ),
        )
      ) {
        return;
      }
      try {
        await deleteWorkbenchCategory(subject, name);
        if (selectedSubject === subject && selectedCategory === name) {
          setSelectedCategory("");
        }
        await refreshAll(true);
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : String(err));
      }
    },
    [t, selectedSubject, selectedCategory, refreshAll],
  );

  const editorSubjectNode = useMemo(
    () => (taxonomy?.subjects ?? []).find((s) => s.id === editor?.subject) ?? null,
    [taxonomy, editor?.subject],
  );
  const editorTextbookTopics = useMemo(
    () =>
      [...textbookTopics.values()].filter(
        (topic) => topic.catalog.subject === editor?.subject,
      ),
    [editor?.subject, textbookTopics],
  );

  return (
    <div className="space-y-5">
      <SpaceSectionHeader
        icon={Layers}
        title={t("Study Workbenches")}
        description={t(
          "Generated single-file HTML study workbenches collect here automatically, organized by subject and topic for live preview, A4 printing, and AI iteration.",
        )}
        action={
          <div className="flex flex-wrap items-center gap-2">
            <input
              ref={fileInputRef}
              type="file"
              accept=".html,.htm"
              multiple
              className="hidden"
              onChange={(e) => void handleUploadFiles(e.target.files)}
            />
            <button
              type="button"
              disabled={uploading}
              onClick={() => fileInputRef.current?.click()}
              className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] px-3 text-[13px] font-medium text-[var(--foreground)] transition-colors hover:bg-[var(--muted)] disabled:opacity-50"
            >
              {uploading ? (
                <Loader2 size={14} className="animate-spin" />
              ) : (
                <FileUp size={14} />
              )}
              {t("Import HTML")}
            </button>
            {!selectedTextbookTopic && (
              <button
                type="button"
                onClick={handleGenerateNewWithAI}
                className="inline-flex h-9 items-center gap-1.5 rounded-lg bg-[var(--primary)] px-3.5 text-[13px] font-medium text-[var(--primary-foreground)] transition-opacity hover:opacity-90"
              >
                <Sparkles size={14} />
                {hasTextbooksForSubject ? t("Textbook contents") : t("Generate with AI")}
              </button>
            )}
          </div>
        }
      />

      {errorMsg && (
        <div className="flex items-center justify-between rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-2.5 text-xs text-red-600 dark:text-red-400">
          <span>{errorMsg}</span>
          <button
            type="button"
            aria-label={t("Close")}
            onClick={() => setErrorMsg(null)}
          >
            <X size={14} />
          </button>
        </div>
      )}

      {notice && (
        <div className="flex items-center justify-between rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-600 dark:text-emerald-400">
          <span>{notice}</span>
          <button
            type="button"
            aria-label={t("Close")}
            onClick={() => setNotice(null)}
          >
            <X size={14} />
          </button>
        </div>
      )}

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-[280px_minmax(0,1fr)]">
        {/* ── Left Subject & Sub-Topic Tree ───────────────────────────── */}
        <aside className="self-start rounded-xl border border-[var(--border)] bg-[var(--card)] p-2.5">
          <div className="mb-1.5 px-2 py-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--muted-foreground)]">
            {t("Subjects & Topics")}
          </div>

          <div className="space-y-0.5">
            <button
              type="button"
              onClick={() => {
                setSelectedSubject("");
                setSelectedCategory("");
                setSelectedTextbookSectionId("");
                setStarredOnly(false);
              }}
              className={`flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-[13px] transition-colors ${
                !selectedSubject && !starredOnly
                  ? "bg-[var(--primary)]/10 font-semibold text-[var(--primary)]"
                  : "text-[var(--foreground)] hover:bg-[var(--muted)]/60"
              }`}
            >
              <span>{t("All Subjects")}</span>
              <span className="tabular-nums text-xs text-[var(--muted-foreground)]">
                {taxonomy?.total ?? 0}
              </span>
            </button>

            <button
              type="button"
              onClick={() => {
                setStarredOnly((v) => !v);
                setSelectedSubject("");
                setSelectedCategory("");
                setSelectedTextbookSectionId("");
              }}
              className={`flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-[13px] transition-colors ${
                starredOnly
                  ? "bg-amber-500/10 font-semibold text-amber-600 dark:text-amber-400"
                  : "text-[var(--foreground)] hover:bg-[var(--muted)]/60"
              }`}
            >
              <span className="inline-flex items-center gap-1.5">
                <Star size={13} className={starredOnly ? "fill-current" : ""} />
                {t("Starred")}
              </span>
              <span className="tabular-nums text-xs text-[var(--muted-foreground)]">
                {taxonomy?.starred ?? 0}
              </span>
            </button>
          </div>

          <div className="my-2 border-t border-[var(--border)]/70" />

          <ul className="max-h-[62vh] space-y-0.5 overflow-y-auto pr-0.5">
            {(taxonomy?.subjects ?? []).map((subj) => {
              const isSelected = selectedSubject === subj.id && !starredOnly;
              const accent = ACCENT_STYLES[subj.accent] ?? ACCENT_STYLES.slate;
              const subjectTextbooks = textbooks.filter((book) => book.subject === subj.id);
              const visibleCategories = subj.categories.filter(
                (c) => c.count > 0 || c.custom || (isSelected && !subjectTextbooks.length),
              );
              return (
                <li key={subj.id}>
                  <button
                    type="button"
                    aria-expanded={isSelected}
                    onClick={() => {
                      setStarredOnly(false);
                      const atSubject = isSelected && !selectedCategory && !selectedTextbookSectionId;
                      setSelectedSubject(atSubject ? "" : subj.id);
                      setSelectedCategory("");
                      setSelectedTextbookSectionId("");
                    }}
                    className={`flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-[13px] transition-colors ${
                      isSelected && !selectedCategory && !selectedTextbookSectionId
                        ? "bg-[var(--primary)]/10 font-semibold text-[var(--primary)]"
                        : isSelected
                          ? "font-semibold text-[var(--foreground)]"
                          : "text-[var(--foreground)] hover:bg-[var(--muted)]/60"
                    }`}
                  >
                    <span className="inline-flex min-w-0 items-center gap-2 truncate">
                      {isSelected ? (
                        <ChevronDown size={13} className="shrink-0 text-[var(--muted-foreground)]" />
                      ) : (
                        <ChevronRight size={13} className="shrink-0 text-[var(--muted-foreground)]" />
                      )}
                      <span className={`h-2 w-2 shrink-0 rounded-full ${accent.dot}`} />
                      <span className="truncate">{renderLabel(subj)}</span>
                    </span>
                    <span
                      className={`ml-1.5 tabular-nums text-xs ${
                        subj.count > 0
                          ? "font-medium text-[var(--foreground)]"
                          : "text-[var(--muted-foreground)]/60"
                      }`}
                    >
                      {subj.count}
                    </span>
                  </button>

                  {isSelected && (
                    <div className="ml-4 mt-1 space-y-0.5 border-l border-[var(--border)] pl-2">
                      {subjectTextbooks.length > 0 && (
                        <WorkbenchTextbookTree
                          catalogs={subjectTextbooks}
                          selectedSectionId={selectedTextbookSectionId}
                          workbenchesBySection={textbookWorkbenchesBySection}
                          onOpenWorkbench={(workbench) => {
                            void openTextbookWorkbench(workbench);
                          }}
                          onSelect={(sectionId) => {
                            setSelectedCategory("");
                            setSelectedTextbookSectionId(sectionId);
                          }}
                        />
                      )}
                      {visibleCategories.map((cat) => {
                        const isRenaming =
                          renamingCat?.subject === subj.id &&
                          renamingCat?.oldName === cat.name;
                        if (isRenaming) {
                          return (
                            <div key={cat.name} className="flex items-center gap-1 py-0.5">
                              <input
                                autoFocus
                                value={renamingCat.newName}
                                onChange={(e) =>
                                  setRenamingCat({
                                    ...renamingCat,
                                    newName: e.target.value,
                                  })
                                }
                                onKeyDown={(e) => {
                                  if (e.nativeEvent.isComposing) return;
                                  if (e.key === "Enter") void handleCommitRenameCategory();
                                  if (e.key === "Escape") setRenamingCat(null);
                                }}
                                className="min-w-0 flex-1 rounded border border-[var(--border)] bg-[var(--background)] px-1.5 py-0.5 text-xs outline-none"
                              />
                              <button
                                type="button"
                                aria-label={t("Save")}
                                onClick={() => void handleCommitRenameCategory()}
                                className="p-0.5 text-[var(--primary)]"
                              >
                                <Check size={12} />
                              </button>
                              <button
                                type="button"
                                aria-label={t("Cancel")}
                                onClick={() => setRenamingCat(null)}
                                className="p-0.5 text-[var(--muted-foreground)]"
                              >
                                <X size={12} />
                              </button>
                            </div>
                          );
                        }
                        const catActive = selectedCategory === cat.name;
                        return (
                          <div
                            key={cat.name}
                            className="group flex items-center justify-between rounded-md pr-1 hover:bg-[var(--muted)]/50"
                          >
                            <button
                              type="button"
                              onClick={() => {
                                setSelectedTextbookSectionId("");
                                setSelectedCategory(catActive ? "" : cat.name);
                              }}
                              className={`min-w-0 flex-1 truncate rounded-md px-2 py-1 text-left text-xs ${
                                catActive
                                  ? "bg-[var(--primary)]/10 font-semibold text-[var(--primary)]"
                                  : "text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
                              }`}
                            >
                              {cat.name}
                              {cat.count > 0 && (
                                <span className="ml-1 tabular-nums opacity-75">
                                  ({cat.count})
                                </span>
                              )}
                            </button>
                            {cat.custom && (
                              <span className="hidden items-center gap-0.5 group-hover:inline-flex">
                                <button
                                  type="button"
                                  aria-label={t("Rename")}
                                  onClick={() =>
                                    setRenamingCat({
                                      subject: subj.id,
                                      oldName: cat.name,
                                      newName: cat.name,
                                    })
                                  }
                                  className="rounded p-0.5 text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
                                >
                                  <Pencil size={11} />
                                </button>
                                <button
                                  type="button"
                                  aria-label={t("Delete")}
                                  onClick={() =>
                                    void handleDeleteCategory(subj.id, cat.name)
                                  }
                                  className="rounded p-0.5 text-[var(--muted-foreground)] hover:text-red-500"
                                >
                                  <Trash2 size={11} />
                                </button>
                              </span>
                            )}
                          </div>
                        );
                      })}

                      {addingCategoryFor === subj.id ? (
                        <div className="flex items-center gap-1 pt-1">
                          <input
                            autoFocus
                            value={newCategoryName}
                            placeholder={t("New topic folder...")}
                            onChange={(e) => setNewCategoryName(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.nativeEvent.isComposing) return;
                              if (e.key === "Enter") void handleCreateCategory(subj.id);
                              if (e.key === "Escape") {
                                setAddingCategoryFor(null);
                                setNewCategoryName("");
                              }
                            }}
                            className="min-w-0 flex-1 rounded border border-[var(--border)] bg-[var(--background)] px-2 py-1 text-xs outline-none"
                          />
                          <button
                            type="button"
                            aria-label={t("Save")}
                            onClick={() => void handleCreateCategory(subj.id)}
                            className="rounded p-1 text-[var(--primary)] hover:bg-[var(--muted)]"
                          >
                            <Check size={12} />
                          </button>
                        </div>
                      ) : (
                        <button
                          type="button"
                          onClick={() => {
                            setAddingCategoryFor(subj.id);
                            setNewCategoryName("");
                          }}
                          className="mt-1 inline-flex items-center gap-1 px-2 py-1 text-[11.5px] text-[var(--muted-foreground)] hover:text-[var(--primary)]"
                        >
                          <FolderPlus size={12} />
                          {t("Add custom topic")}
                        </button>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </aside>

        {/* ── Main Content Column ─────────────────────────────────────── */}
        <div className="min-w-0 space-y-4">
          {selectedTextbookTopic && (
            <WorkbenchTextbookDetails
              topic={selectedTextbookTopic}
              subjectLabel={textbookSubjectLabel(selectedTextbookTopic.catalog.subject)}
              onGenerate={() => handleGenerateFromTextbook(selectedTextbookTopic)}
            />
          )}
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--border)] bg-[var(--card)] p-3">
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                onClick={() => setSelectedStage("")}
                className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
                  !selectedStage
                    ? "bg-[var(--primary)] text-[var(--primary-foreground)]"
                    : "bg-[var(--muted)]/60 text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
                }`}
              >
                {t("All Stages")}
              </button>
              {(taxonomy?.stages ?? []).map((st) => (
                <button
                  key={st.id}
                  type="button"
                  onClick={() =>
                    setSelectedStage(selectedStage === st.id ? "" : st.id)
                  }
                  className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
                    selectedStage === st.id
                      ? "bg-[var(--primary)] text-[var(--primary-foreground)]"
                      : "bg-[var(--muted)]/60 text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
                  }`}
                >
                  {renderLabel(st)}
                  {st.count > 0 ? ` (${st.count})` : ""}
                </button>
              ))}
            </div>

            <div className="relative min-w-[210px] flex-1 sm:max-w-xs">
              <Search
                size={14}
                className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--muted-foreground)]"
              />
              <input
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder={t("Search title, topic, or tag...")}
                className="h-8.5 w-full rounded-lg border border-[var(--border)] bg-[var(--background)] pl-8 pr-7 text-xs outline-none focus:border-[var(--primary)]/60"
              />
              {searchQuery && (
                <button
                  type="button"
                  aria-label={t("Clear")}
                  onClick={() => setSearchQuery("")}
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
                >
                  <X size={13} />
                </button>
              )}
            </div>
          </div>

          {selectedTag && (
            <div className="flex items-center gap-2 text-xs text-[var(--muted-foreground)]">
              <span>{t("Filtered by tag:")}</span>
              <span className="inline-flex items-center gap-1 rounded-full bg-[var(--primary)]/10 px-2.5 py-0.5 font-medium text-[var(--primary)]">
                #{selectedTag}
                <button
                  type="button"
                  aria-label={t("Clear")}
                  onClick={() => setSelectedTag("")}
                >
                  <X size={12} />
                </button>
              </span>
            </div>
          )}

          {loading ? (
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              {[1, 2, 3, 4].map((n) => (
                <div
                  key={n}
                  className="h-48 animate-pulse rounded-xl border border-[var(--border)] bg-[var(--card)] p-4"
                />
              ))}
            </div>
          ) : items.length === 0 && selectedTextbookTopic ? (
            <p className="rounded-xl border border-dashed border-[var(--border)] bg-[var(--card)] px-4 py-8 text-center text-sm text-[var(--muted-foreground)]">
              {t("No study workbenches in this view yet")}
            </p>
          ) : items.length === 0 ? (
            <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-[var(--border)] bg-[var(--card)]/60 px-6 py-14 text-center">
              <div className="mb-3 grid h-12 w-12 place-items-center rounded-2xl bg-[var(--primary)]/10 text-[var(--primary)]">
                <Layers size={22} />
              </div>
              <h3 className="text-sm font-semibold text-[var(--foreground)]">
                {t("No study workbenches in this view yet")}
              </h3>
              <p className="mt-1.5 max-w-md text-xs leading-relaxed text-[var(--muted-foreground)]">
                {t(
                  'Ask in Chat to "Generate a study workbench for <topic>" and it will be saved here automatically, or import an existing .html file.',
                )}
              </p>
              <div className="mt-5 flex flex-wrap items-center justify-center gap-2.5">
                <button
                  type="button"
                  onClick={handleGenerateNewWithAI}
                  className="inline-flex h-9 items-center gap-1.5 rounded-lg bg-[var(--primary)] px-3.5 text-xs font-medium text-[var(--primary-foreground)] hover:opacity-90"
                >
                  <Wand2 size={14} />
                  {hasTextbooksForSubject ? t("Textbook contents") : t("Generate in Chat")}
                </button>
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] px-3.5 text-xs font-medium hover:bg-[var(--muted)]"
                >
                  <FileUp size={14} />
                  {t("Import .html File")}
                </button>
              </div>
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              {items.map((item) => {
                const accent =
                  ACCENT_STYLES[item.subject_accent] ?? ACCENT_STYLES.slate;
                const stageText = stageLabelMap.get(item.stage) || item.stage;
                const textbookTopic = textbookTopics.get(item.textbook_section_id);
                return (
                  <article
                    key={item.id}
                    className="flex flex-col justify-between rounded-xl border border-[var(--border)] bg-[var(--card)] p-4 transition-shadow hover:shadow-md"
                  >
                    <div>
                      <div className="mb-2.5 flex items-start justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span
                            className={`inline-flex items-center rounded-md border px-2 py-0.5 text-[11px] font-semibold ${accent.badge}`}
                          >
                            {renderLabel(item.subject_label)}
                          </span>
                          {item.category && !textbookTopic && (
                            <button
                              type="button"
                              onClick={() => {
                                setSelectedSubject(item.subject);
                                setSelectedCategory(item.category);
                                setSelectedTextbookSectionId("");
                              }}
                              className="rounded-md bg-[var(--muted)] px-2 py-0.5 text-[11px] font-medium text-[var(--foreground)] hover:bg-[var(--muted)]/80"
                            >
                              {item.category}
                            </button>
                          )}
                          {stageText && item.stage !== "general" && (
                            <span className="rounded-md border border-[var(--border)] px-1.5 py-0.5 text-[11px] text-[var(--muted-foreground)]">
                              {stageText}
                            </span>
                          )}
                        </div>

                        <Tooltip
                          label={item.starred ? t("Unstar") : t("Star")}
                        >
                          <button
                            type="button"
                            aria-label={item.starred ? t("Unstar") : t("Star")}
                            onClick={() => void handleToggleStar(item)}
                            className={`rounded-md p-1 transition-colors ${
                              item.starred
                                ? "text-amber-500"
                                : "text-[var(--muted-foreground)] hover:text-amber-500"
                            }`}
                          >
                            <Star
                              size={15}
                              className={item.starred ? "fill-current" : ""}
                            />
                          </button>
                        </Tooltip>
                      </div>

                      <button
                        type="button"
                        onClick={() => void openViewer(item)}
                        className="block w-full text-left text-[15px] font-semibold leading-snug text-[var(--foreground)] hover:text-[var(--primary)]"
                      >
                        {item.title}
                      </button>

                      {item.summary && (
                        <p className="mt-1.5 line-clamp-2 text-xs leading-relaxed text-[var(--muted-foreground)]">
                          {item.summary}
                        </p>
                      )}

                      {textbookTopic && (
                        <a
                          href={workbenchTextbookPdfUrl(textbookTopic)}
                          target="_blank"
                          rel="noreferrer"
                          className="mt-2 inline-flex items-center gap-1.5 text-xs text-[var(--primary)] hover:underline"
                        >
                          <BookOpenCheck size={13} className="shrink-0" aria-hidden="true" />
                          {textbookTopic.volume.title} · {textbookTopic.section.title}
                        </a>
                      )}

                      {item.tags.length > 0 && (
                        <div className="mt-2.5 flex flex-wrap gap-1">
                          {item.tags.slice(0, 6).map((tag) => (
                            <button
                              key={tag}
                              type="button"
                              onClick={() => setSelectedTag(tag)}
                              className="rounded-full bg-[var(--muted)]/70 px-2 py-0.5 text-[11px] text-[var(--muted-foreground)] hover:text-[var(--primary)]"
                            >
                              #{tag}
                            </button>
                          ))}
                        </div>
                      )}
                    </div>

                    <div className="mt-4 border-t border-[var(--border)]/70 pt-3">
                      <div className="mb-2.5 flex items-center justify-between text-[11px] text-[var(--muted-foreground)]">
                        <span>
                          {formatSize(item.size_bytes)} ·{" "}
                          {formatWorkbenchTime(item.updated_at, i18n.language)}
                        </span>
                        {item.source_session_id && (
                          <Link
                            href={scopedUrl(`/chat/${item.source_session_id}`)}
                            className="inline-flex items-center gap-1 hover:text-[var(--primary)]"
                          >
                            {t("Source chat")}
                            <ExternalLink size={11} />
                          </Link>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center justify-between gap-1.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => void openViewer(item)}
                            className="inline-flex h-7.5 items-center gap-1 rounded-md bg-[var(--primary)] px-2.5 text-xs font-medium text-[var(--primary-foreground)] hover:opacity-90"
                          >
                            <Eye size={13} />
                            {t("Preview")}
                          </button>

                          <Tooltip
                            label={t("Load in Chat to revise or add cards")}
                          >
                            <button
                              type="button"
                              onClick={() => handleIterateWorkbench(item)}
                              className="inline-flex h-7.5 items-center gap-1 rounded-md border border-[var(--border)] px-2 text-xs text-[var(--foreground)] hover:bg-[var(--muted)]"
                            >
                              <MessageSquarePlus size={12} />
                              {t("Iterate")}
                            </button>
                          </Tooltip>

                          <Tooltip
                            label={t(
                              "Create a sibling topic with the same template",
                            )}
                          >
                            <button
                              type="button"
                              onClick={() => handleSiblingTopic(item)}
                              className="inline-flex h-7.5 items-center gap-1 rounded-md border border-[var(--border)] px-2 text-xs text-[var(--foreground)] hover:bg-[var(--muted)]"
                            >
                              <CopyPlus size={12} />
                              {t("Remix")}
                            </button>
                          </Tooltip>

                          <Tooltip
                            label={t(
                              "Generate practice quiz from this workbench",
                            )}
                          >
                            <button
                              type="button"
                              onClick={() => handleGenerateQuiz(item)}
                              className="inline-flex h-7.5 items-center gap-1 rounded-md border border-[var(--border)] px-2 text-xs text-[var(--foreground)] hover:bg-[var(--muted)]"
                            >
                              <BookOpenCheck size={12} />
                              {t("Quiz")}
                            </button>
                          </Tooltip>
                        </div>

                        <div className="flex items-center gap-0.5">
                          <Tooltip label={t("Edit classification")}>
                            <button
                              type="button"
                              aria-label={t("Edit classification")}
                              onClick={() => openEditor(item)}
                              className="rounded-md p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
                            >
                              <Pencil size={13} />
                            </button>
                          </Tooltip>
                          <Tooltip label={t("Download .html")}>
                            <a
                              href={workbenchDownloadUrl(item.id)}
                              download={item.filename}
                              aria-label={t("Download .html")}
                              className="rounded-md p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
                            >
                              <Download size={13} />
                            </a>
                          </Tooltip>
                          <Tooltip label={t("Delete")}>
                            <button
                              type="button"
                              aria-label={t("Delete")}
                              onClick={() => void handleDelete(item)}
                              className="rounded-md p-1.5 text-[var(--muted-foreground)] hover:bg-red-500/10 hover:text-red-500"
                            >
                              <Trash2 size={13} />
                            </button>
                          </Tooltip>
                        </div>
                      </div>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </div>

      {/* ── Classification & Metadata Editor Modal ────────────────────── */}
      {editor && (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
        >
          <div className="max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-2xl border border-[var(--border)] bg-[var(--card)] p-5 shadow-xl">
            <div className="mb-4 flex items-center justify-between">
              <h3 className="text-base font-semibold">
                {t("Edit Workbench Classification")}
              </h3>
              <button
                type="button"
                aria-label={t("Close")}
                onClick={() => setEditor(null)}
                className="rounded-md p-1 text-[var(--muted-foreground)] hover:bg-[var(--muted)]"
              >
                <X size={16} />
              </button>
            </div>

            {editor.error && (
              <p className="mb-3 rounded-lg bg-red-500/10 px-3 py-2 text-xs text-red-600">
                {editor.error}
              </p>
            )}

            <div className="space-y-3.5 text-xs">
              <div>
                <label className="mb-1 block font-medium">{t("Title")}</label>
                <input
                  value={editor.title}
                  onChange={(e) => setEditor({ ...editor, title: e.target.value })}
                  className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-sm outline-none focus:border-[var(--primary)]"
                />
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label className="mb-1 block font-medium">{t("Subject")}</label>
                  <select
                    value={editor.subject}
                    onChange={(e) =>
                      setEditor({
                        ...editor,
                        subject: e.target.value,
                        category: "",
                        textbookSectionId: "",
                      })
                    }
                    className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-sm outline-none"
                  >
                    {(taxonomy?.subjects ?? []).map((s) => (
                      <option key={s.id} value={s.id}>
                        {renderLabel(s)}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label className="mb-1 block font-medium">{t("Stage")}</label>
                  <select
                    value={editor.stage}
                    onChange={(e) =>
                      setEditor({
                        ...editor,
                        stage: e.target.value,
                        textbookSectionId:
                          e.target.value === "senior-high"
                            ? editor.textbookSectionId
                            : "",
                      })
                    }
                    className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-sm outline-none"
                  >
                    {(taxonomy?.stages ?? []).map((st) => (
                      <option key={st.id} value={st.id}>
                        {renderLabel(st)}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div>
                <label className="mb-1 block font-medium">
                  {t("Textbook section")}
                </label>
                <select
                  value={editor.textbookSectionId}
                  onChange={(e) => {
                    const sectionId = e.target.value;
                    const topic = textbookTopics.get(sectionId);
                    if (!topic) {
                      setEditor({
                        ...editor,
                        textbookSectionId: "",
                      });
                      return;
                    }
                    setEditor({
                      ...editor,
                      textbookSectionId: sectionId,
                      subject: topic.catalog.subject,
                      category: topic.chapter.title,
                      stage: "senior-high",
                    });
                  }}
                  className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-sm outline-none"
                >
                  <option value="">{t("Not bound to a textbook section")}</option>
                  {editorTextbookTopics.map((topic) => (
                    <option key={topic.section.id} value={topic.section.id}>
                      {topic.volume.title} · {topic.chapter.title} · {topic.section.number} {topic.section.title}
                    </option>
                  ))}
                </select>
                <p className="mt-1 text-[11px] leading-snug text-[var(--muted-foreground)]">
                  {t(
                    "Selecting a textbook section files the workbench under that knowledge point and fills in its subject and chapter.",
                  )}
                </p>
              </div>

              <div>
                <label className="mb-1 block font-medium">
                  {t("Chapter / Sub-topic (select preset or type custom)")}
                </label>
                <input
                  list="workbench-category-suggestions"
                  value={editor.category}
                  onChange={(e) =>
                    setEditor({ ...editor, category: e.target.value })
                  }
                  disabled={Boolean(editor.textbookSectionId)}
                  placeholder={t("e.g. Elementary Functions")}
                  className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-sm outline-none focus:border-[var(--primary)] disabled:cursor-not-allowed disabled:opacity-60"
                />
                <datalist id="workbench-category-suggestions">
                  {(editorSubjectNode?.categories ?? []).map((cat) => (
                    <option key={cat.name} value={cat.name} />
                  ))}
                </datalist>
              </div>

              <div>
                <label className="mb-1 block font-medium">
                  {t("Tags (comma-separated)")}
                </label>
                <input
                  value={editor.tagsInput}
                  onChange={(e) =>
                    setEditor({ ...editor, tagsInput: e.target.value })
                  }
                  placeholder={t("exponential, logarithm, domain")}
                  className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-sm outline-none focus:border-[var(--primary)]"
                />
              </div>

              <div>
                <label className="mb-1 block font-medium">{t("Summary")}</label>
                <textarea
                  rows={2}
                  value={editor.summary}
                  onChange={(e) =>
                    setEditor({ ...editor, summary: e.target.value })
                  }
                  className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-sm outline-none focus:border-[var(--primary)]"
                />
              </div>
            </div>

            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setEditor(null)}
                className="rounded-lg border border-[var(--border)] px-3.5 py-1.5 text-xs font-medium hover:bg-[var(--muted)]"
              >
                {t("Cancel")}
              </button>
              <button
                type="button"
                disabled={editor.saving}
                onClick={() => void handleSaveEditor()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--primary)] px-4 py-1.5 text-xs font-medium text-[var(--primary-foreground)] disabled:opacity-50"
              >
                {editor.saving && <Loader2 size={13} className="animate-spin" />}
                {t("Save")}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── Live Interactive HTML Workbench Viewer Modal ──────────────── */}
      {viewer && (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 p-2 sm:p-5"
        >
          <div
            className={`flex flex-col overflow-hidden rounded-2xl border border-[var(--border)] bg-[var(--card)] shadow-2xl ${
              viewer.fullscreen
                ? "h-[98vh] w-[99vw]"
                : "h-[90vh] w-full max-w-6xl"
            }`}
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border)] px-4 py-2.5">
              <div className="min-w-0 flex-1">
                <h3 className="truncate text-sm font-semibold">
                  {viewer.item.title}
                </h3>
                <p className="truncate text-[11px] text-[var(--muted-foreground)]">
                  {renderLabel(viewer.item.subject_label)}
                  {viewer.item.category ? ` · ${viewer.item.category}` : ""}
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-1.5">
                <div className="inline-flex rounded-lg border border-[var(--border)] bg-[var(--muted)]/50 p-0.5">
                  <button
                    type="button"
                    onClick={() => setViewer({ ...viewer, viewport: "desktop" })}
                    className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs ${
                      viewer.viewport === "desktop"
                        ? "bg-[var(--card)] font-medium shadow-sm"
                        : "text-[var(--muted-foreground)]"
                    }`}
                  >
                    <Monitor size={13} />
                    {t("Desktop")}
                  </button>
                  <button
                    type="button"
                    onClick={() => setViewer({ ...viewer, viewport: "mobile" })}
                    className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs ${
                      viewer.viewport === "mobile"
                        ? "bg-[var(--card)] font-medium shadow-sm"
                        : "text-[var(--muted-foreground)]"
                    }`}
                  >
                    <Smartphone size={13} />
                    {t("Mobile")}
                  </button>
                </div>

                <button
                  type="button"
                  onClick={() => handleIterateWorkbench(viewer.item)}
                  className="inline-flex h-8 items-center gap-1 rounded-lg border border-[var(--border)] px-2.5 text-xs font-medium hover:bg-[var(--muted)]"
                >
                  <MessageSquarePlus size={13} />
                  {t("Iterate")}
                </button>

                <button
                  type="button"
                  onClick={handlePrintViewer}
                  className="inline-flex h-8 items-center gap-1 rounded-lg border border-[var(--border)] px-2.5 text-xs font-medium hover:bg-[var(--muted)]"
                >
                  <Printer size={13} />
                  {t("Print / PDF")}
                </button>

                <a
                  href={workbenchDownloadUrl(viewer.id)}
                  download={viewer.item.filename}
                  className="inline-flex h-8 items-center gap-1 rounded-lg border border-[var(--border)] px-2.5 text-xs font-medium hover:bg-[var(--muted)]"
                >
                  <Download size={13} />
                  {t("Download")}
                </a>

                <Tooltip label={t("Open in new tab")}>
                  <a
                    href={workbenchPreviewUrl(viewer.id)}
                    target="_blank"
                    rel="noopener noreferrer"
                    aria-label={t("Open in new tab")}
                    className="inline-flex h-8 items-center gap-1 rounded-lg border border-[var(--border)] px-2 text-xs text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
                  >
                    <ExternalLink size={13} />
                  </a>
                </Tooltip>

                <Tooltip label={t("Toggle fullscreen")}>
                  <button
                    type="button"
                    aria-label={t("Toggle fullscreen")}
                    onClick={() =>
                      setViewer({ ...viewer, fullscreen: !viewer.fullscreen })
                    }
                    className="rounded-lg p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)]"
                  >
                    {viewer.fullscreen ? (
                      <Minimize2 size={15} />
                    ) : (
                      <Maximize2 size={15} />
                    )}
                  </button>
                </Tooltip>

                <button
                  type="button"
                  aria-label={t("Close")}
                  onClick={() => setViewer(null)}
                  className="rounded-lg p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)]"
                >
                  <X size={16} />
                </button>
              </div>
            </div>

            <div className="flex flex-1 items-center justify-center overflow-auto bg-slate-100/80 p-2 dark:bg-slate-900/60">
              {viewer.loading ? (
                <div className="flex items-center gap-2 text-sm text-[var(--muted-foreground)]">
                  <Loader2 size={18} className="animate-spin" />
                  {t("Loading workbench...")}
                </div>
              ) : viewer.error ? (
                <p className="text-sm text-red-500">{viewer.error}</p>
              ) : (
                <iframe
                  ref={iframeRef}
                  title={viewer.item.title}
                  srcDoc={viewer.detail?.html ?? ""}
                  sandbox="allow-scripts allow-modals"
                  className={`h-full rounded-xl border border-[var(--border)] bg-white shadow-sm transition-all ${
                    viewer.viewport === "mobile"
                      ? "w-[390px] max-w-full"
                      : "w-full"
                  }`}
                />
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
