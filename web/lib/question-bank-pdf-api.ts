import type { SchemaPdfImportCategory, SchemaPdfImportSummary } from "@/contracts/generated/api";
import { apiUrl, requestJson } from "@/shared/api/client";

const ROOT = "/api/question-notebook/practice/pdf-imports";

export type PdfQuestionType =
  | "single_choice"
  | "multi_choice"
  | "true_false"
  | "fill_blank"
  | "short_answer";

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
  status: "pending" | "imported" | "duplicate";
  entry_id: number | null;
}

export type PdfImportSummary = SchemaPdfImportSummary;

export interface PdfImportBatch extends PdfImportSummary {
  questions: PdfImportQuestion[];
}

export function canRetryPdfImport(document: PdfImportSummary): boolean {
  return document.deleted_at == null && document.status === "draft" && !document.result?.total;
}

function batchUrl(id: string, suffix = "") {
  return apiUrl(`${ROOT}/${encodeURIComponent(id)}${suffix}`);
}

export function listPdfImports(signal?: AbortSignal) {
  return requestJson<PdfImportSummary[]>(apiUrl(`${ROOT}?include_deleted=true`), { cache: "no-store", signal });
}

export function uploadPdfImport(file: File) {
  const body = new FormData();
  body.append("file", file);
  return requestJson<PdfImportBatch>(apiUrl(ROOT), { method: "POST", body });
}

export function getPdfImport(id: string, signal?: AbortSignal) {
  return requestJson<PdfImportBatch>(batchUrl(id), { cache: "no-store", signal });
}

export function retryPdfImport(id: string, revision: number) {
  return requestJson<PdfImportBatch>(batchUrl(id, "/retry"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ revision }),
  });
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

export function updatePdfImport(batch: PdfImportBatch, commit = false) {
  // The API owns final status and entry IDs. Send only rows that can still change.
  const questions = batch.questions.filter(question => question.status === "pending").map(question => {
    const { status, entry_id, ...draft } = question;
    return draft;
  });
  return requestJson<PdfImportBatch>(batchUrl(batch.id, commit ? "/commit" : ""), {
    method: commit ? "POST" : "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ revision: batch.revision, questions }),
  });
}
