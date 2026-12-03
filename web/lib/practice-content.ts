const ORIGINAL_PDF_EXCERPT = /^!\[Original PDF (question|solution)\]\((\/api\/question-notebook\/practice\/pdf-imports\/[a-f0-9]{32}\/excerpt\/\d+\/\d+\/\d+)\)$/gm;

export function hasOriginalPdfQuestion(content: string): boolean {
  return content.match(ORIGINAL_PDF_EXCERPT)?.some(line => line.startsWith("![Original PDF question]")) ?? false;
}

/** Keep the original as a reference when the learner edits the transcription. */
export function editedPdfMarkdown(content: string): string {
  return content.replace(ORIGINAL_PDF_EXCERPT, "![PDF $1]($2)");
}

export function practiceMarkdown(content: string): string {
  const excerpts = content.match(ORIGINAL_PDF_EXCERPT);
  if (excerpts) return excerpts.join("\n\n");
  // Older generated stems can put a fenced block directly after prose.
  return content.replace(/([^\n])(```[\w+-]*[ \t]*\r?\n)/g, "$1\n\n$2");
}
