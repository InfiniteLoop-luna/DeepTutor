"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Check, ChevronLeft, ChevronRight, FileUp, ImagePlus, Loader2, Plus, RotateCcw, Trash2, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { getTextbookCatalog, type TextbookCatalog } from "@/lib/notebook-api";
import {
  canRetryPdfImport,
  getPdfImport,
  listPdfImports,
  mergeCompletedAnalysis,
  pdfImportSourceUrl,
  retryPdfImport,
  solvePdfQuestion,
  setPdfImportCategory,
  setPdfImportDeleted,
  updatePdfImport,
  uploadPdfImport,
  uploadPhotoImport,
  type PdfImportBatch,
  type PdfImportQuestion,
  type PdfImportSummary,
  type ImportTarget,
  type MarkFilter,
} from "@/lib/question-bank-pdf-api";
import { randomUuid } from "@/lib/random-uuid";
import { isApiError } from "@/shared/api/errors";
import PdfImportLibrary from "./PdfImportLibrary";
import PdfImportPreview from "./PdfImportPreview";
import PdfQuestionEditor, {
  pdfQuestionCanBeApproved,
  pdfQuestionHasValidPages,
  pdfQuestionHasValidTags,
} from "./PdfQuestionEditor";

const PDF_SIZE_LIMIT = 50 * 1024 * 1024;
const PHOTO_COUNT_LIMIT = 10;
const PHOTO_SIZE_LIMIT = 10 * 1024 * 1024;
const PHOTO_BATCH_SIZE_LIMIT = 40 * 1024 * 1024;
const POLL_INTERVAL = 3000;
const PDF_QUESTION_LIMIT = 500;
const button = "inline-flex items-center justify-center gap-1.5 rounded-lg border border-border px-3 py-2 text-sm font-medium hover:bg-muted disabled:opacity-40";
const primaryButton = "inline-flex items-center justify-center gap-1.5 rounded-lg bg-primary px-3 py-2 text-sm font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-40";

function questionStatus(question: PdfImportQuestion) {
  if (question.status === "updated_mistake") return "Updated mistake";
  if (question.status === "imported") return "Imported";
  if (question.status === "duplicate") return "Duplicate";
  return question.approved ? "Approved" : "Pending review";
}

function questionSnippet(text: string) {
  return text
    .replace(/\$+/g, "")
    .replace(/\\(?:left|right|mathbf|mathrm|text|qquad|quad)\b/g, "")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 34);
}

function firstQuestion(batch: PdfImportBatch) {
  return batch.questions.find(question => question.approved && question.status === "pending")
    ?? batch.questions.find(question => question.status === "pending") ?? batch.questions[0];
}

export default function QuestionBankPdfImport({
  onImported,
  onClose,
  onBrowseSource,
  active = true,
  initialTarget = "bank",
}: {
  onImported: () => void | Promise<void>;
  onClose?: () => void;
  onBrowseSource?: (id: string) => void;
  active?: boolean;
  initialTarget?: ImportTarget;
}) {
  const { t } = useTranslation();
  const titleId = useId();
  const pdfInputRef = useRef<HTMLInputElement>(null);
  const photoInputRef = useRef<HTMLInputElement>(null);
  const cameraRef = useRef<HTMLInputElement>(null);
  const [target, setTarget] = useState<ImportTarget>(initialTarget);
  const [filterMode, setFilterMode] = useState<MarkFilter>("by_marks");
  const [autoSolve, setAutoSolve] = useState(true);
  const [solving, setSolving] = useState<string[]>([]);
  const writing = useRef(false);
  const [summaries, setSummaries] = useState<PdfImportSummary[] | null>(null);
  const [batch, setBatch] = useState<PdfImportBatch | null>(null);
  const [catalog, setCatalog] = useState<TextbookCatalog | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [previewPage, setPreviewPage] = useState(1);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState<"upload" | "open" | "save" | "commit" | "category" | "retry" | "delete" | "restore" | null>(null);
  const [error, setError] = useState("");
  const [stale, setStale] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [listAttempt, setListAttempt] = useState(0);
  const [pollError, setPollError] = useState(false);
  const [notice, setNotice] = useState("");
  const [analysisReady, setAnalysisReady] = useState(false);
  const lastServerDraft = useRef<PdfImportBatch | null>(null);
  const dirtyRef = useRef(false);
  const lastStatus = useRef<PdfImportBatch["status"] | null>(null);
  // The draft becomes reviewable while the background answer/diagnosis pass is
  // still running, so polling follows `analysis_pending` after `processing`.
  const pollId = batch && (batch.status === "processing" || batch.analysis_pending) ? batch.id : null;
  const libraryOpen = !batch;
  const isPhoto = batch?.source_kind === "photo";
  const isMistake = batch?.target === "mistakes";
  const batchSourceLabel = batch?.photo_filenames?.length
    ? batch.photo_filenames.join(" · ")
    : batch?.filename ?? "";
  const uploadOptions = { target, filter_mode: filterMode, auto_solve: autoSolve };

  useEffect(() => {
    dirtyRef.current = dirty;
  }, [dirty]);

  useEffect(() => {
    if (!libraryOpen || busy) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;

    async function load() {
      try {
        const next = await listPdfImports(controller.signal);
        if (controller.signal.aborted) return;
        setSummaries(next);
        setLoadError("");
        if (next.some(document => document.status === "processing")) {
          timer = setTimeout(() => void load(), POLL_INTERVAL);
        }
      } catch (err) {
        if (!controller.signal.aborted) setLoadError(err instanceof Error ? err.message : String(err));
      }
    }

    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [libraryOpen, busy, listAttempt]);

  useEffect(() => {
    const controller = new AbortController();
    void getTextbookCatalog().then(next => {
      if (!controller.signal.aborted) setCatalog(next);
    }).catch(() => {});
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!pollId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;

    async function poll(id: string) {
      try {
        const next = await getPdfImport(id, controller.signal);
        if (controller.signal.aborted) return;
        setPollError(false);
        if (writing.current || (lastServerDraft.current?.id === id && next.revision < lastServerDraft.current.revision)) {
          timer = setTimeout(() => void poll(id), POLL_INTERVAL);
          return;
        }
        setSummaries(current => current?.map(item => item.id === id ? next : item) ?? null);
        const wasProcessing = lastStatus.current === "processing";
        lastStatus.current = next.status;
        if (dirtyRef.current) {
          // Never discard edits in progress: offer the refreshed draft instead.
          if (!next.analysis_pending && next.revision !== lastServerDraft.current?.revision) setAnalysisReady(true);
        } else {
          lastServerDraft.current = next;
          setBatch(next);
          if (wasProcessing && next.status !== "processing") {
            const first = firstQuestion(next);
            setSelectedId(first?.id ?? null);
            setPreviewPage(first?.page || 1);
          }
        }
        if (next.status !== "processing" && !next.analysis_pending) {
          return;
        }
      } catch {
        if (controller.signal.aborted) return;
        setPollError(true);
      }
      timer = setTimeout(() => void poll(id), POLL_INTERVAL);
    }

    timer = setTimeout(() => void poll(pollId), POLL_INTERVAL);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [pollId]);

  function selectQuestion(question?: PdfImportQuestion) {
    setSelectedId(question?.id ?? null);
    setPreviewPage(question?.page || 1);
  }

  function receive(next: PdfImportBatch, keepSelection = false) {
    lastServerDraft.current = next;
    setBatch(next);
    setFilterMode(next.filter_mode ?? "by_marks");
    setAutoSolve(next.auto_solve ?? true);
    setSummaries(current => {
      if (!current) return current;
      return current.some(item => item.id === next.id)
        ? current.map(item => item.id === next.id ? next : item)
        : [next, ...current];
    });
    setDirty(false);
    setPollError(false);
    setAnalysisReady(false);
    lastStatus.current = next.status;
    if (!keepSelection || !next.questions.some(question => question.id === selectedId)) {
      selectQuestion(firstQuestion(next));
    }
  }

  function applyAnalysisUpdate() {
    if (!batch) return;
    void run("open", async () => {
      const latest = await getPdfImport(batch.id);
      const merged = mergeCompletedAnalysis(lastServerDraft.current, batch, latest);
      if (dirty && merged) {
        lastServerDraft.current = latest;
        setBatch(merged);
        setAnalysisReady(false);
      } else if (allowLeaving()) receive(latest, true);
    });
  }

  async function run(action: NonNullable<typeof busy>, operation: () => Promise<void>) {
    if (writing.current) return false;
    writing.current = true;
    setBusy(action);
    setError("");
    setStale(false);
    setNotice("");
    try {
      await operation();
      return true;
    } catch (err) {
      setError(err instanceof Error ? t(err.message) : String(err));
      setStale(isApiError(err) && err.status === 409 && (action === "save" || action === "commit" || action === "retry"));
      return false;
    } finally {
      writing.current = false;
      setBusy(null);
    }
  }

  function allowLeaving() {
    return !dirty || window.confirm(t("Discard unsaved review edits?"));
  }

  function closeBatch() {
    if (!allowLeaving()) return;
    setBatch(null);
    setDirty(false);
    setError("");
    setStale(false);
    setNotice("");
  }

  function openBatch(id: string) {
    if (allowLeaving()) void run("open", async () => receive(await getPdfImport(id)));
  }

  function recognizeAgain(document: PdfImportSummary, useOcr = false) {
    if (dirty || document.pending_count !== 0) {
      const message = dirty
        ? t("Discard unsaved changes and run recognition again? New results replace the draft after recognition succeeds.")
        : t("Run recognition again? New results replace the draft after recognition succeeds.");
      if (!window.confirm(message)) return;
    }
    const options = batch?.id === document.id && isMistake ? { filter_mode: filterMode, auto_solve: autoSolve } : {};
    void run("retry", async () => receive(await retryPdfImport(document.id, document.revision, {
      ...options, ...(useOcr ? { use_ocr_fallback: true } : {}),
    })));
  }

  function saveCategory(id: string, category: string | null) {
    return run("category", async () => {
      const saved = await setPdfImportCategory(id, category);
      setSummaries(current => current?.map(item => item.id === id ? { ...item, category: saved.category } : item) ?? null);
      setNotice(t("Source category saved."));
    });
  }

  function changeDeleted(document: PdfImportSummary, deleted: boolean) {
    if (deleted && !window.confirm(t("Move the import for {{filename}} to Deleted?", { filename: document.filename }))) return;
    void run(deleted ? "delete" : "restore", async () => {
      const updated = await setPdfImportDeleted(document.id, document.revision, deleted);
      setSummaries(current => current?.map(item => item.id === document.id ? updated : item) ?? null);
      setNotice(t(deleted ? "Import moved to Deleted." : "Import restored."));
    });
  }

  function uploadPdf(file: File) {
    if (!/\.pdf$/i.test(file.name)) {
      setError(t("Choose a PDF file."));
      return;
    }
    if (!file.size || file.size > PDF_SIZE_LIMIT) {
      setError(t("Choose a non-empty PDF up to 50 MB."));
      return;
    }
    if (allowLeaving()) void run("upload", async () => receive(await uploadPdfImport(file, uploadOptions)));
  }

  function uploadPhotos(files: File[]) {
    if (files.some(file => !/^(image\/(jpeg|png|webp))$/i.test(file.type) && !/\.(jpe?g|png|webp)$/i.test(file.name))) {
      setError(t("Choose JPEG, PNG or WebP photos."));
      return;
    }
    if (files.length > PHOTO_COUNT_LIMIT) {
      setError(t("Choose up to 10 photos at a time."));
      return;
    }
    if (files.some(file => file.size === 0)) {
      setError(t("Choose non-empty photo files."));
      return;
    }
    if (files.some(file => file.size > PHOTO_SIZE_LIMIT) ||
        files.reduce((size, file) => size + file.size, 0) > PHOTO_BATCH_SIZE_LIMIT) {
      setError(t("Choose photos up to 10 MB each and 40 MB in total."));
      return;
    }
    if (allowLeaving()) void run("upload", async () => receive(await uploadPhotoImport(files, uploadOptions)));
  }

  useEffect(() => {
    if (!active || !libraryOpen || busy) return;
    function paste(event: ClipboardEvent) {
      const files = Array.from(event.clipboardData?.items ?? [])
        .filter(item => item.kind === "file" && item.type.startsWith("image/"))
        .flatMap(item => item.getAsFile() ?? []);
      if (!files.length) return;
      event.preventDefault();
      uploadPhotos(files);
    }
    window.addEventListener("paste", paste);
    return () => window.removeEventListener("paste", paste);
  });

  async function solveQuestion(source: PdfImportBatch, question: PdfImportQuestion) {
    if (solving.includes(question.id)) return;
    setSolving(current => [...current, question.id]);
    setError("");
    try {
      const result = await solvePdfQuestion(source.id, question);
      const { correct_answer, explanation, answer_source, explanation_source, ai_judgment,
        error_causes, difficulty, textbook_section_id } = result;
      changeQuestion(question.id, { correct_answer, explanation, answer_source, explanation_source, ai_judgment,
        error_causes, difficulty, textbook_section_id });
    } catch (err) {
      setError(err instanceof Error ? t(err.message) : String(err));
    } finally {
      setSolving(current => current.filter(id => id !== question.id));
    }
  }

  function changeQuestion(id: string, patch: Partial<PdfImportQuestion>) {
    setBatch(current => current ? {
      ...current,
      questions: current.questions.map(question => {
        if (question.id !== id) return question;
        const next = { ...question, ...patch };
        if (patch.approved === undefined) {
          const valid = pdfQuestionCanBeApproved(next, current.page_count);
          const becameNonEmpty = !question.question.trim() && Boolean(next.question.trim());
          next.approved = valid && (question.approved || (!isPhoto && becameNonEmpty));
        }
        return next;
      }),
    } : current);
    setDirty(true);
    setNotice("");
  }

  function setAllApprovals(approve: boolean) {
    setBatch(current => current ? {
      ...current,
      questions: current.questions.map(question => {
        if (question.status !== "pending") return question;
        if (!approve) return { ...question, approved: false };
        return pdfQuestionCanBeApproved(question, current.page_count)
          ? { ...question, approved: true }
          : question;
      }),
    } : current);
    setDirty(true);
    setNotice("");
  }

  function addQuestion() {
    if (!batch) return;
    const page = Math.max(1, Math.min(previewPage, batch.page_count));
    const question: PdfImportQuestion = {
      id: randomUuid(), page, end_page: page, number: "", question: "", correct_answer: "",
      question_type: "short_answer", options: {}, explanation: "", difficulty: "", tags: [],
      textbook_section_id: "", approved: false, status: "pending", entry_id: null,
    };
    setBatch({ ...batch, questions: [...batch.questions, question] });
    selectQuestion(question);
    setDirty(true);
    setNotice("");
  }

  function removeQuestion() {
    if (!row || !batch || row.status !== "pending" || !window.confirm(t("Remove this question from the draft?"))) return;
    const questions = batch.questions.filter(question => question.id !== row.id);
    setBatch({ ...batch, questions });
    selectQuestion(questions[index] ?? questions[index - 1]);
    setDirty(true);
    setNotice("");
  }

  function submit(commit: boolean) {
    if (!batch) return;
    void run(commit ? "commit" : "save", async () => {
      let next: PdfImportBatch;
      try {
        next = await updatePdfImport(batch, commit);
      } catch (err) {
        if (!batch.analysis_pending || !isApiError(err) || err.status !== 409) throw err;
        const latest = await getPdfImport(batch.id);
        const merged = mergeCompletedAnalysis(lastServerDraft.current, batch, latest);
        if (!merged) throw err;
        next = await updatePdfImport(merged, commit);
      }
      receive(next, !commit);
      if (commit) await onImported();
      else setNotice(t("Draft saved"));
    });
  }

  const rows = batch?.questions ?? [];
  const index = rows.findIndex(question => question.id === selectedId);
  const row = rows[index];
  const approved = rows.filter(question => question.status === "pending" && question.approved).length;
  const pending = rows.filter(question => question.status === "pending" && !question.approved).length;
  const eligiblePending = batch
    ? rows.filter(
        question =>
          question.status === "pending" &&
          !question.approved &&
          pdfQuestionCanBeApproved(question, batch.page_count),
      ).length
    : 0;
  const canEdit = batch?.status === "draft" && !busy;
  const rowLocked = !canEdit || row?.status !== "pending" || solving.includes(row?.id ?? "");
  const canWriteBatch = canEdit && !solving.length;
  const canApprove = row && batch && pdfQuestionCanBeApproved(row, batch.page_count);
  const hasInvalidMetadata = batch && rows.some(question => question.status === "pending" && (
    !pdfQuestionHasValidPages(question, batch.page_count) || !pdfQuestionHasValidTags(question)
  ));

  const recognitionSettings = (
    <fieldset disabled={!!busy || !!solving.length} className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
      <label>
        {t("Select mistakes")}{" "}
        <select value={filterMode} onChange={event => setFilterMode(event.target.value as MarkFilter)} className="rounded-md border border-border bg-background px-2 py-1">
          <option value="by_marks">{t("Use correction marks")}</option>
          <option value="all_as_mistakes">{t("Treat every question as a mistake")}</option>
        </select>
      </label>
      <label className="flex items-center gap-2"><input type="checkbox" checked={autoSolve} onChange={event => setAutoSolve(event.target.checked)} />{t("Fill missing answers and diagnose mistakes with AI")}</label>
    </fieldset>
  );
  function questionOption(question: PdfImportQuestion) {
    return <option key={question.id} value={question.id}>
      {t(isPhoto ? "Photo {{page}}" : "Original PDF page {{page}}", { page: question.page || 1 })} · {question.number || rows.indexOf(question) + 1} · {t(questionStatus(question))} · {questionSnippet(question.question)}
    </option>;
  }
  return (
    <section aria-labelledby={titleId} className="space-y-4 rounded-xl border border-border bg-card p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id={titleId} className="flex items-center gap-2 text-base font-semibold">
          <FileUp size={18} aria-hidden="true" />
          {t("Import from PDFs and photos")}
        </h2>
        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={pdfInputRef}
            type="file"
            accept="application/pdf,.pdf"
            aria-label={t("Choose PDF")}
            hidden
            disabled={Boolean(busy)}
            onChange={event => {
              const file = event.target.files?.[0];
              if (file) uploadPdf(file);
              event.target.value = "";
            }}
          />
          {!batch && <button type="button" onClick={() => pdfInputRef.current?.click()} disabled={Boolean(busy)} className={button}>
            <FileUp size={15} aria-hidden="true" />
            {t("Choose PDF")}
          </button>}
          <input
            ref={photoInputRef}
            type="file"
            accept="image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp"
            multiple
            aria-label={t("Choose question photos")}
            hidden
            disabled={Boolean(busy)}
            onChange={event => {
              const files = Array.from(event.target.files ?? []);
              if (files.length) uploadPhotos(files);
              event.target.value = "";
            }}
          />
          {!batch && <button type="button" onClick={() => photoInputRef.current?.click()} disabled={Boolean(busy)} className={primaryButton}>
            <ImagePlus size={15} aria-hidden="true" />
            {t("Upload photos")}
          </button>}
          {!batch && <><input ref={cameraRef} type="file" hidden capture="environment" accept="image/jpeg,image/png,image/webp"
            onChange={event => { const files = Array.from(event.target.files ?? []); if (files.length) uploadPhotos(files); event.target.value = ""; }} />
            <button type="button" disabled={!!busy} className={button} onClick={() => cameraRef.current?.click()}>{t("Take photo")}</button></>}
          {onClose && (
            <button
              type="button"
              onClick={() => { if (allowLeaving()) onClose(); }}
              disabled={Boolean(busy) || !!solving.length}
              aria-label={t("Close import")}
              className="rounded-lg p-2 hover:bg-muted disabled:opacity-40"
            >
              <X size={17} />
            </button>
          )}
        </div>
      </div>
      {busy && (
        <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 size={15} className="animate-spin" />
          {busy === "upload" ? t("Uploading…") : t("Processing…")}
        </p>
      )}
      {error && (
        <div className="space-y-2 break-words rounded-lg bg-destructive/10 p-3 text-sm text-destructive">
          <p role="alert">{error}</p>
          {stale && batch && (
            <button type="button" className={button} disabled={Boolean(busy)} onClick={() => openBatch(batch.id)}>
              {t("Reload saved draft")}
            </button>
          )}
        </div>
      )}
      {notice && <p role="status" className="text-sm text-foreground">{notice}</p>}
      {analysisReady && batch && (
        <div role="status" className="flex flex-wrap items-center gap-2 rounded-lg bg-primary/5 p-3 text-sm">
          <span>{t("AI answers and diagnoses are ready for this draft.")}</span>
          <button type="button" className={button} disabled={Boolean(busy)} onClick={applyAnalysisUpdate}>
            {t("Refresh draft")}
          </button>
        </div>
      )}
      {batch?.analysis_pending && (
        <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 size={15} className="animate-spin" />
          {t("Filling answers and diagnoses in the background…")}
        </p>
      )}
      <div hidden={!libraryOpen} className="space-y-3">
        <div className="space-y-3 rounded-xl border border-dashed border-border bg-muted/20 p-4"
          onDragOver={event => { if (event.dataTransfer.types.includes("Files")) event.preventDefault(); }}
          onDrop={event => {
            event.preventDefault();
            if (busy) return;
            const files = Array.from(event.dataTransfer.files);
            if (files.length === 1 && /\.pdf$/i.test(files[0].name)) uploadPdf(files[0]);
            else if (files.length) uploadPhotos(files);
          }}>
          <p className="text-sm font-medium">{t("Drop photos or a PDF here, or paste a screenshot.")}</p>
          <label className="flex items-center gap-2 text-sm">{t("Import into")}
            <select value={target} disabled={!!busy} onChange={event => setTarget(event.target.value as ImportTarget)} className="rounded-md border border-border bg-background px-2 py-1">
              <option value="bank">{t("Question Bank")}</option><option value="mistakes">{t("Mistakes")}</option>
            </select>
          </label>
          {target === "mistakes" && recognitionSettings}
        </div>
        <p className="text-sm text-muted-foreground">
          {t("Upload a PDF up to 50 MB and 250 pages, or up to 10 JPEG, PNG, or WebP photos (10 MB each, 40 MB total). Review the recognized questions before importing them.")}
        </p>
        {loadError && (
          <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
            <p role="status">{t("Could not load saved imports.")} {loadError}</p>
            <button type="button" className={button} disabled={Boolean(busy)} onClick={() => {
              setLoadError("");
              setListAttempt(attempt => attempt + 1);
            }}>{t("Retry")}</button>
          </div>
        )}
        {summaries ? (
          <PdfImportLibrary
            documents={summaries}
            busy={Boolean(busy)}
            onOpen={openBatch}
            onBrowseSource={onBrowseSource}
            onSaveCategory={saveCategory}
            onRetry={recognizeAgain}
            onChangeDeleted={changeDeleted}
          />
        ) : !loadError && !busy && (
          <p role="status" className="text-sm text-muted-foreground">{t("Loading…")}</p>
        )}
      </div>
      {batch && (
        <>
          <button type="button" onClick={closeBatch} disabled={Boolean(busy) || !!solving.length} className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-sm text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40">
            <ChevronLeft size={16} aria-hidden="true" />
            {t("Back to sources")}
          </button>
          {isMistake && canRetryPdfImport(batch) && recognitionSettings}
          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-3">
            <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
              <p className="min-w-0 break-all text-sm font-medium" title={batchSourceLabel}>{batchSourceLabel}</p>
              {batch.status === "draft" && (
                <p aria-live="polite" className="shrink-0 text-xs text-muted-foreground">
                  {t("{{pending}} pending · {{approved}} approved", { pending, approved })}
                </p>
              )}
            </div>
            {batch.status === "draft" && (
              <div className="flex flex-wrap items-center justify-end gap-2">
                {canRetryPdfImport(batch) && (
                  <button type="button" className={button} disabled={!canWriteBatch} onClick={() => recognizeAgain(batch)}>
                    <RotateCcw size={15} aria-hidden="true" />
                    {t("Recognize again")}
                  </button>
                )}
                {eligiblePending > 0 && (
                  <button type="button" className={button} disabled={!canEdit} onClick={() => setAllApprovals(true)}>
                    <Check size={15} aria-hidden="true" />
                    {t("Approve all ({{count}})", { count: eligiblePending })}
                  </button>
                )}
                {approved > 0 && (
                  <button type="button" className={button} disabled={!canEdit} onClick={() => setAllApprovals(false)}>
                    {t("Clear approvals")}
                  </button>
                )}
                <button type="button" className={button} disabled={!canWriteBatch || !dirty || Boolean(hasInvalidMetadata)} onClick={() => submit(false)}>{t("Save draft")}</button>
                <button type="button" className={primaryButton} disabled={!canWriteBatch || !approved || Boolean(hasInvalidMetadata)} onClick={() => submit(true)}>
                  {t("Import approved questions ({{count}})", { count: approved })}
                </button>
              </div>
            )}
          </div>
          {batch.status === "draft" && hasInvalidMetadata && (
            <p className="text-xs text-destructive">{t("Fix the invalid page range or tags before saving this draft.")}</p>
          )}
          {batch.result && (
            <div role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-muted/60 px-3 py-2 text-sm">
              <span>{isMistake ? t("Added {{created}} mistakes and updated {{updated}} existing questions.", { created: batch.result.imported, updated: batch.result.updated_mistakes ?? 0 })
                : t("Imported {{created}} questions; skipped {{duplicates}} duplicates.", { created: batch.result.imported, duplicates: batch.result.duplicates })}</span>
              {onBrowseSource && batch.result.total > 0 && (
                <button type="button" className="rounded-md px-2 py-1 text-sm font-medium text-primary hover:bg-primary/10" onClick={() => { if (allowLeaving()) onBrowseSource(batch.id); }}>
                  {t("Browse imported questions")}
                </button>
              )}
            </div>
          )}
          {!!batch.warnings.length && (
            <ul className="space-y-1 rounded-lg bg-muted/60 px-3 py-2 text-sm text-muted-foreground">
              {batch.warnings.map((warning, i) => <li className="break-words" key={`${i}:${warning}`}>{t(warning)}</li>)}
            </ul>
          )}
          <div className="grid min-w-0 items-start gap-4 lg:grid-cols-[minmax(0,1.08fr)_minmax(0,1fr)]">
            <PdfImportPreview
              key={batch.id}
              url={pdfImportSourceUrl(batch.id)}
              photoSourceId={isPhoto ? batch.id : undefined}
              page={previewPage}
              pageCount={batch.page_count}
              onPageChange={setPreviewPage}
              cropQuestion={row}
              allowAnswerCrop={isMistake}
              disabled={rowLocked}
              onCrop={row ? changes => changeQuestion(row.id, changes) : undefined}
            />
            <div className="min-w-0 space-y-3 rounded-xl border border-border p-3 sm:p-4">
              {batch.status === "needs_vision" ? (
                <div className="space-y-3 text-sm">
                  <p>{t("A vision model is needed to recognize this page.")}</p>
                  <a className="block text-primary underline" href="/settings#document-parsing" target="_blank" rel="noreferrer">{t("Configure vision model")}</a>
                  <button type="button" className={button} disabled={!!busy} onClick={() => recognizeAgain(batch)}>{t("Recognize again")}</button>
                  <button type="button" className={button} disabled={!!busy} onClick={() => recognizeAgain(batch, true)}>{t("Quick local recognition · Verify results")}</button>
                </div>
              ) : batch.status === "processing" ? (
                <div className="space-y-2 text-sm">
                  <p role="status" className="flex items-center gap-2 font-medium">
                    <Loader2 size={15} className="animate-spin" />
                    {t(isPhoto ? "Recognizing photos" : "Recognizing PDF")}
                  </p>
                  <p className="text-muted-foreground">{t("You can close this view and return to the saved import later.")}</p>
                  {pollError && <p role="status" className="text-muted-foreground">{t("Waiting to reconnect to the import.")}</p>}
                </div>
              ) : (
                <>
                  {!!rows.length && (
                    <div className="flex items-center gap-1.5">
                      <button type="button" disabled={index <= 0 || Boolean(busy)} onClick={() => selectQuestion(rows[index - 1])} aria-label={t("Previous question")} className="shrink-0 rounded-md p-1.5 hover:bg-muted disabled:opacity-40">
                        <ChevronLeft size={17} />
                      </button>
                      <select
                        aria-label={t("Select a question to review")}
                        value={selectedId ?? ""}
                        disabled={Boolean(busy)}
                        onChange={event => selectQuestion(rows.find(question => question.id === event.target.value))}
                        className="w-full min-w-0 rounded-lg border border-border bg-background px-2 py-2 text-xs"
                      >
                        {isMistake ? <>
                          <optgroup label={t("Selected mistakes")}>{rows.filter(q => q.approved && q.status === "pending").map(questionOption)}</optgroup>
                          <optgroup label={t("Unselected questions")}>{rows.filter(q => !q.approved && q.status === "pending").map(questionOption)}</optgroup>
                          {rows.some(q => q.status !== "pending") && <optgroup label={t("Imported")}>{rows.filter(q => q.status !== "pending").map(questionOption)}</optgroup>}
                        </> : rows.map(questionOption)}
                      </select>
                      <button type="button" disabled={index >= rows.length - 1 || Boolean(busy)} onClick={() => selectQuestion(rows[index + 1])} aria-label={t("Next question")} className="shrink-0 rounded-md p-1.5 hover:bg-muted disabled:opacity-40">
                        <ChevronRight size={17} />
                      </button>
                    </div>
                  )}
                  {row ? (
                    <>
                      <p className="text-xs font-medium text-muted-foreground">{t(questionStatus(row))}</p>
                      <PdfQuestionEditor
                        key={`${batch.id}:${batch.revision}:${row.id}`}
                        question={row}
                        pageCount={batch.page_count}
                        isPhoto={isPhoto}
                        importTarget={batch.target ?? "bank"}
                        catalog={catalog}
                        disabled={rowLocked}
                        sourceId={batch.id}
                        mistakeSourceId={isMistake ? batch.id : undefined}
                        solving={solving.includes(row.id)}
                        onSolve={() => void solveQuestion(batch, row)}
                        onChange={changes => {
                          changeQuestion(row.id, changes);
                          if (changes.page && changes.page >= 1 && changes.page <= batch.page_count) setPreviewPage(changes.page);
                        }}
                      />
                      {row.status === "pending" && (
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <button
                            type="button"
                            onClick={() => changeQuestion(row.id, { approved: !row.approved })}
                            disabled={!canEdit || (!row.approved && !canApprove)}
                            className={row.approved ? button : primaryButton}
                          >
                            <Check size={15} aria-hidden="true" />
                            {row.approved ? t("Revoke approval") : t("Approve question")}
                          </button>
                          <button type="button" onClick={removeQuestion} disabled={rowLocked} className={`${button} text-destructive`}>
                            <Trash2 size={15} aria-hidden="true" />
                            {t("Remove")}
                          </button>
                          {!canApprove && (
                            <p className="w-full text-xs text-muted-foreground">{t("Check the page range, tags, and question before approving. Answers are optional.")}</p>
                          )}
                        </div>
                      )}
                    </>
                  ) : (
                    <p className="text-sm text-muted-foreground">{t(batch.status === "draft" ? "No questions were recognized. Add a question from the original source." : "No questions in this import.")}</p>
                  )}
                  {batch.status === "draft" && rows.length < PDF_QUESTION_LIMIT && (
                    <button type="button" onClick={addQuestion} disabled={!canEdit} className={button}>
                      <Plus size={15} aria-hidden="true" />
                      {t("Add question")}
                    </button>
                  )}
                </>
              )}
            </div>
          </div>
        </>
      )}
    </section>
  );
}
