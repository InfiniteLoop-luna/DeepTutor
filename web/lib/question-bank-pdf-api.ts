import type { SchemaPdfImportCategory, SchemaPdfImportSummary } from "@/contracts/generated/api";
import type { ErrorCause, QuestionPdfSource } from "@/lib/notebook-api";
import { scopedUrl } from "@/lib/workspace-scope";
import { apiUrl, requestJson } from "@/shared/api/client";

const ROOT = "/api/question-notebook/practice/pdf-imports";

export type PdfQuestionType =
  | "single_choice"
  | "multi_choice"
  | "true_false"
  | "fill_blank"
  | "short_answer";

export type CropBox = [number, number, number, number];
export type ImportTarget = "bank" | "mistakes";
export type MarkFilter = "by_marks" | "all_as_mistakes";
export type PdfDedupAction =
  | "auto"
  | "merge_existing"
  | "merge_mistake"
  | "save_as_variant"
  | "save_new";
export interface PdfDedupMatch {
  entry_id: number;
  root_entry_id: number;
  question_preview: string;
  correct_answer?: string;
  match_kind: "exact" | "similar";
  similarity: number;
  parameters_differ?: boolean;
  suggested_action: Exclude<PdfDedupAction, "auto">;
}
export interface PhotoImportOptions {
  target: ImportTarget;
  filter_mode: MarkFilter;
  auto_solve: boolean;
}

export interface PdfImportQuestion {
  id: string;
  page: number;
  end_page: number;
  number: string;
  question: string;
  correct_answer: string;
  question_type: PdfQuestionType;
  options: Record<string, string>;
  explanation: string;
  difficulty: string;
  tags: string[];
  textbook_section_id: string;
  approved: boolean;
  status: "pending" | "imported" | "duplicate" | "updated_mistake";
  entry_id: number | null;
  figure_crop?: CropBox | null;
  answer_crop?: CropBox | null;
  user_answer?: string;
  ai_judgment?: string;
  error_causes?: ErrorCause[];
  mark_status?: "wrong" | "partial" | "correct" | "unmarked";
  answer_source?: "photo" | "ai" | "";
  explanation_source?: "photo" | "ai" | "";
  dedup_action?: PdfDedupAction;
  dedup_target_id?: number | null;
  dedup_match?: PdfDedupMatch | null;
}

export type PdfImportSummary = Omit<
  SchemaPdfImportSummary,
  "status" | "result" | "analysis_pending" | keyof PhotoImportOptions
> &
  Partial<PhotoImportOptions> & {
    status: SchemaPdfImportSummary["status"] | "needs_vision";
    result: (NonNullable<SchemaPdfImportSummary["result"]> & { updated_mistakes?: number }) | null;
    /** Older servers omit this; false means no background analysis is running. */
    analysis_pending?: boolean;
  };

export interface PdfImportBatch extends PdfImportSummary {
  questions: PdfImportQuestion[];
}

/** Accept an isolated analysis completion without losing unsaved review edits. */
export function mergeCompletedAnalysis(base: PdfImportBatch | null, local: PdfImportBatch, latest: PdfImportBatch): PdfImportBatch | null {
  if (!base?.analysis_pending || latest.analysis_pending || latest.status !== "draft" ||
      base.id !== latest.id || local.id !== base.id || local.revision !== base.revision ||
      latest.revision !== base.revision + 1) return null;
  const originals = new Map(base.questions.map(q => [q.id, q]));
  const analyzed = new Map(latest.questions.map(q => [q.id, q]));
  // Retry recognition, another tab's commit and a different question set
  // are genuine conflicts, even when they happen to advance one revision.
  if (originals.size !== analyzed.size || base.questions.some(q => analyzed.get(q.id)?.status !== q.status)) return null;
  const questions = local.questions.map(q => {
    const original = originals.get(q.id);
    const fresh = analyzed.get(q.id);
    if (!original || !fresh) return q;
    if (q === original) return fresh;
    // Approvals and tags do not affect the solution. When the learner has
    // changed the question, their answer, or the diagnosis, keep that row
    // intact so stale AI suggestions cannot be saved against the edits.
    const fields = Object.keys(q) as (keyof PdfImportQuestion)[];
    if (
      fields.some(
        key =>
          key !== "approved" &&
          key !== "tags" &&
          key !== "dedup_action" &&
          key !== "dedup_match" &&
          q[key] !== original[key]
      )
    )
      return q;
    return {
      ...fresh,
      approved: q.approved,
      tags: q.tags,
      ...(q.dedup_action !== undefined ? { dedup_action: q.dedup_action } : {}),
    };
  });
  return { ...latest, questions };
}

export function canRetryPdfImport(document: PdfImportSummary): boolean {
  return document.deleted_at == null && ["draft", "needs_vision"].includes(document.status) && !document.result?.total;
}

function batchUrl(id: string, suffix = "") {
  return apiUrl(`${ROOT}/${encodeURIComponent(id)}${suffix}`);
}

export function listPdfImports(signal?: AbortSignal) {
  return requestJson<PdfImportSummary[]>(apiUrl(`${ROOT}?include_deleted=true`), { cache: "no-store", signal });
}

function uploadForm(options?: PhotoImportOptions) {
  const body = new FormData();
  if (options) {
    body.append("target", options.target);
    body.append("filter_mode", options.filter_mode);
    body.append("auto_solve", String(options.auto_solve));
  }
  return body;
}

export function uploadPdfImport(file: File, options?: PhotoImportOptions) {
  const body = uploadForm(options);
  body.append("file", file);
  return requestJson<PdfImportBatch>(apiUrl(ROOT), { method: "POST", body });
}

export function uploadPhotoImport(files: File[], options?: PhotoImportOptions) {
  const body = uploadForm(options);
  for (const file of files) body.append("files", file);
  return requestJson<PdfImportBatch>(apiUrl(`${ROOT}/photos`), { method: "POST", body });
}

export function getPdfImport(id: string, signal?: AbortSignal) {
  return requestJson<PdfImportBatch>(batchUrl(id), { cache: "no-store", signal });
}

export function retryPdfImport(id: string, revision: number, options?: Partial<Omit<PhotoImportOptions, "target">> & { use_ocr_fallback?: boolean }) {
  return requestJson<PdfImportBatch>(batchUrl(id, "/retry"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ revision, ...options }),
  });
}

export function solvePdfQuestion(id: string, question: PdfImportQuestion) {
  const { status, entry_id, dedup_match, ...draft } = question;
  void status;
  void entry_id;
  void dedup_match;
  return requestJson<typeof draft>(batchUrl(id, `/questions/${encodeURIComponent(question.id)}/solve`), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(draft),
  });
}

export function pdfCropUrl(id: string, page: number, box: CropBox) {
  return batchUrl(id, `/crop/${page}/${box.join("/")}`);
}

export function setPdfImportDeleted(id: string, revision: number, deleted: boolean) {
  const suffix = deleted ? "" : "/restore";
  return requestJson<PdfImportSummary>(batchUrl(id, `${suffix}?revision=${revision}`), {
    method: deleted ? "DELETE" : "POST",
  });
}

export function setPdfImportCategory(id: string, category: string | null) {
  return requestJson<SchemaPdfImportCategory>(batchUrl(id), {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ category }),
  });
}

export function pdfImportSourceUrl(id: string) {
  return batchUrl(id, "/source");
}

export function photoImportSourceUrl(id: string, page: number, workspaceId?: string) {
  return scopedUrl(`${ROOT}/${encodeURIComponent(id)}/photo/${page}`, workspaceId);
}

export function questionImportSourceUrl(source: QuestionPdfSource, workspaceId?: string) {
  return source.source_kind === "photo"
    ? photoImportSourceUrl(source.document_id, source.page, workspaceId)
    : scopedUrl(`${ROOT}/${encodeURIComponent(source.document_id)}/source#page=${source.page}`, workspaceId);
}

export function updatePdfImport(batch: PdfImportBatch, commit = false) {
  // The API owns final status and entry IDs. Send only rows that can still change.
  const questions = batch.questions.filter(question => question.status === "pending").map(question => {
    const { status, entry_id, dedup_match, ...draft } = question;
    void status;
    void entry_id;
    void dedup_match;
    return draft;
  });
  return requestJson<PdfImportBatch>(batchUrl(batch.id, commit ? "/commit" : ""), {
    method: commit ? "POST" : "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ revision: batch.revision, questions }),
  });
}
