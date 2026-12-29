import { mapMarkdownProse } from "@/lib/markdown-fences";
import { scopedUrl } from "@/lib/workspace-scope";

const ORIGINAL_PDF_EXCERPT = /^!\[Original PDF (question|solution)\]\((\/api\/question-notebook\/practice\/pdf-imports\/[a-f0-9]{32}\/excerpt\/\d+\/\d+\/\d+)\)$/gm;

export function hasOriginalPdfQuestion(content: string): boolean {
  return content.match(ORIGINAL_PDF_EXCERPT)?.some(line => line.startsWith("![Original PDF question]")) ?? false;
}

/** Keep the original as a reference when the learner edits the transcription. */
export function editedPdfMarkdown(content: string): string {
  return content.replace(ORIGINAL_PDF_EXCERPT, "![PDF $1]($2)");
}

// JSON decoding can turn \ne into a newline and "e". Older imports then
// wrapped both halves in extra dollars. Match only a single broken formula,
// leaving separate $x$ and $e y$ spans and display blocks alone.
const SPLIT_INEQUALITY = /(?<![\\$])\$(\$?)([a-zA-Z0-9_{}^()+.-]+)\1[ \t]*\r?\n\1(eq?)[ \t]+([a-zA-Z0-9_{}^()+.-]+)\1\$(?!\$)/g;

function repairPracticeMath(content: string): string {
  if (!content.includes("$") || (!content.includes("**") && !/\n\$?eq?[ \t]/.test(content))) return content;
  return mapMarkdownProse(content, prose =>
    prose.split(/(`+[^`]*`+)/g).map((part, index) => {
      if (index % 2) return part;
      return part
        .replace(SPLIT_INEQUALITY, (_, _extra, left, suffix, right) =>
          "$" + left + "\\n" + suffix + " " + right + "$",
        )
        // CommonMark needs a boundary between a punctuation-ended strong
        // span and the next word, e.g. **...$a+b=1$**且.
        .replace(/(\*\*[^*\n]*\$\*\*)(?=[\p{L}\p{N}])/gu, "$1 ")
        .replace(/([\p{L}\p{N}])(?=\*\*\$[^*\n]*\*\*)/gu, "$1 ");
    }).join(""),
  );
}

export function practiceMarkdown(content: string, workspaceId?: string): string {
  const excerpts = content.match(ORIGINAL_PDF_EXCERPT);
  // Older generated stems can put a fenced block directly after prose.
  const body = excerpts ? excerpts.join("\n\n") : repairPracticeMath(content.replace(/([^\n])(```[\w+-]*[ \t]*\r?\n)/g, "$1\n\n$2"));
  if (workspaceId === undefined) return body;
  return body.replace(
    /(\/api\/question-notebook\/practice\/pdf-imports\/[a-f0-9]{32}\/(?:crop\/\d+\/\d+\/\d+\/\d+\/\d+|excerpt\/\d+\/\d+\/\d+))(?=\))/g,
    path => scopedUrl(path, workspaceId),
  );
}

export function answerValues(answer: string, count: number): string[] {
  if (answer) {
    try {
      const values: unknown = JSON.parse(answer);
      if (Array.isArray(values) && values.length === count && values.every(v => typeof v === "string")) {
        return values;
      }
    } catch {
      // Older drafts may contain free text instead of a per-part answer array.
    }
  }
  return Array(count).fill("");
}

export function displayPracticeAnswer(answer?: string | null, count?: number): string {
  if (!answer || !count) return answer || "";
  return answerValues(answer, count).map((value, i) => "(" + (i + 1) + ") " + (value || "—")).join("\n\n");
}
