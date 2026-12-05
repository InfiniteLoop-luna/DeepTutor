import { scopedUrl } from "@/lib/workspace-scope";

const ORIGINAL_PDF_EXCERPT = /^!\[Original PDF (question|solution)\]\((\/api\/question-notebook\/practice\/pdf-imports\/[a-f0-9]{32}\/excerpt\/\d+\/\d+\/\d+)\)$/gm;

export function hasOriginalPdfQuestion(content: string): boolean {
  return content.match(ORIGINAL_PDF_EXCERPT)?.some(line => line.startsWith("![Original PDF question]")) ?? false;
}

/** Keep the original as a reference when the learner edits the transcription. */
export function editedPdfMarkdown(content: string): string {
  return content.replace(ORIGINAL_PDF_EXCERPT, "![PDF $1]($2)");
}

export function practiceMarkdown(content: string, workspaceId?: string): string {
  const excerpts = content.match(ORIGINAL_PDF_EXCERPT);
  // Older generated stems can put a fenced block directly after prose.
  const body = excerpts ? excerpts.join("\n\n") : content.replace(/([^\n])(```[\w+-]*[ \t]*\r?\n)/g, "$1\n\n$2");
  if (workspaceId === undefined) return body;
  return body.replace(
    /(\/api\/question-notebook\/practice\/pdf-imports\/[a-f0-9]{32}\/(?:crop\/\d+\/\d+\/\d+\/\d+\/\d+|excerpt\/\d+\/\d+\/\d+))(?=\))/g,
    path => scopedUrl(path, workspaceId),
  );
}
