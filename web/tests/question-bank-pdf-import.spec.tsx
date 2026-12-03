import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import QuestionBankPdfImport from "@/components/space/question-bank/QuestionBankPdfImport";
import PdfQuestionEditor, { pdfQuestionCanBeApproved } from "@/components/space/question-bank/PdfQuestionEditor";
import { initI18n } from "@/i18n/init";
import type { PdfImportBatch, PdfImportQuestion, PdfImportSummary } from "@/lib/question-bank-pdf-api";

vi.mock("@/components/space/question-bank/PdfImportPreview", () => ({
  default: ({ page }: { page: number }) => <span>{`Preview page ${page}`}</span>,
}));

initI18n("en");

function question(id: string, page: number): PdfImportQuestion {
  return {
    id, page, end_page: page, number: id, question: `Question ${id}`, correct_answer: "42",
    question_type: "short_answer", options: {}, explanation: "", difficulty: "", tags: [],
    textbook_section_id: "", approved: false, status: "pending", entry_id: null,
  };
}

it("renders the printed question and solution when the transcription is incomplete", async () => {
  const path = `/api/question-notebook/practice/pdf-imports/${"0".repeat(32)}/excerpt`;
  const row = {
    ...question("1", 1),
    question_type: "single_choice" as const,
    question: `Incorrect stem\n\n![Original PDF question](${path}/1/50/120)`,
    options: { A: "Incorrect formula", B: "" },
    explanation: `Incomplete solution\n\n![Original PDF solution](${path}/2/20/240)`,
  };
  const onChange = vi.fn();
  render(<PdfQuestionEditor question={row} pageCount={2} catalog={null} disabled={false} onChange={onChange} />);
  const preview = within(screen.getByLabelText("Rendered preview"));
  expect(await preview.findByRole("img", { name: "Original PDF question" })).toHaveAttribute("src", expect.stringContaining("/1/50/120"));
  expect(await preview.findByRole("img", { name: "Original PDF solution" })).toHaveAttribute("src", expect.stringContaining("/2/20/240"));
  expect(preview.queryByText(/Incorrect|Incomplete/)).toBeNull();

  fireEvent.click(screen.getByText("Edit question & LaTeX source"));
  fireEvent.change(screen.getByLabelText("Question"), {
    target: { value: row.question.replace("Incorrect stem", "Corrected stem") },
  });
  expect(onChange).toHaveBeenCalledWith({ question: `Corrected stem\n\n![PDF question](${path}/1/50/120)` });
});

it("commits only reviewed questions and keeps the rest available for editing", async () => {
  const first = question("1", 1);
  const second = question("2", 3);
  const draft: PdfImportBatch = {
    id: "source", created_at: 1, page_count: 4, filename: "paper.pdf", status: "draft",
    category: null, warnings: [], result: null, questions: [first, second], revision: 1, pending_count: 2, deleted_at: null,
  };
  const imported: PdfImportBatch = {
    ...draft, questions: [{ ...first, approved: true, status: "imported", entry_id: 12 }, second],
    result: { imported: 1, duplicates: 0, total: 1 }, revision: 2, pending_count: 1,
  };
  const send = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, options) => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path.endsWith("/curriculum")) return Response.json({ edition: "", volumes: [] });
    if (path.endsWith("/commit")) return Response.json(imported);
    if (options?.method === "PUT") return Response.json({ ...imported, revision: 3 });
    return Response.json(options?.method === "POST" ? draft : []);
  });
  const onImported = vi.fn();
  render(<QuestionBankPdfImport onImported={onImported} />);
  fireEvent.change(screen.getByLabelText("Choose PDF"), {
    target: { files: [new File(["test"], "paper.pdf", { type: "application/pdf" })] },
  });

  expect(await screen.findByText("Preview page 1")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Import approved questions (0)" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Approve question" }));
  expect(send.mock.calls.some(([url]) => String(url).includes("/commit"))).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Import approved questions (1)" }));

  expect(await screen.findByText("Imported 1 questions; skipped 0 duplicates.")).toBeInTheDocument();
  expect(onImported).toHaveBeenCalledTimes(1);
  const commitRequest = send.mock.calls.find(([url]) => String(url).includes("/commit"))?.[1];
  const commitBody = JSON.parse(String(commitRequest?.body));
  expect(commitBody.questions.filter((row: PdfImportQuestion) => row.approved).map((row: PdfImportQuestion) => row.id)).toEqual([first.id]);
  expect(commitBody.revision).toBe(1);
  expect(screen.getByText("Preview page 3")).toBeInTheDocument();
  expect(screen.getByDisplayValue("Question 2")).toBeEnabled();

  fireEvent.change(screen.getByLabelText("Correct answer"), { target: { value: "43" } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  expect(await screen.findByText("PDF draft saved.")).toBeInTheDocument();
  const saveRequest = send.mock.calls.find(([, options]) => options?.method === "PUT")?.[1];
  const saveBody = JSON.parse(String(saveRequest?.body));
  expect(saveBody.questions).toHaveLength(1);
  expect(saveBody.questions[0]).toMatchObject({ id: second.id, correct_answer: "43", approved: false });
});

it("allows approving questions without answers and supports approve-all batch flow", async () => {
  const first: PdfImportQuestion = {
    ...question("1", 1),
    question_type: "single_choice",
    options: { A: "", B: "", C: "", D: "" },
    correct_answer: "",
  };
  const second: PdfImportQuestion = {
    ...question("2", 2),
    correct_answer: "",
  };
  const draft: PdfImportBatch = {
    id: "source-empty", created_at: 1, page_count: 2, filename: "no-ans.pdf", status: "draft",
    category: null, warnings: [], result: null, questions: [first, second], revision: 1, pending_count: 2, deleted_at: null,
  };
  const imported: PdfImportBatch = {
    ...draft,
    status: "imported",
    pending_count: 0,
    questions: [
      { ...first, approved: true, status: "imported", entry_id: 21 },
      { ...second, approved: true, status: "imported", entry_id: 22 },
    ],
    result: { imported: 2, duplicates: 0, total: 2 },
    revision: 2,
  };
  const send = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, options) => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path.endsWith("/curriculum")) return Response.json({ edition: "", volumes: [] });
    if (path.endsWith("/commit")) return Response.json(imported);
    return Response.json(options?.method === "POST" ? draft : []);
  });
  const onImported = vi.fn();
  render(<QuestionBankPdfImport onImported={onImported} />);
  fireEvent.change(screen.getByLabelText("Choose PDF"), {
    target: { files: [new File(["test"], "no-ans.pdf", { type: "application/pdf" })] },
  });

  expect(await screen.findByText("Preview page 1")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Approve question" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Approve all (2)" }));
  expect(screen.getByRole("button", { name: "Import approved questions (2)" })).toBeEnabled();

  // Editing an already-approved question while keeping a valid stem keeps its approval.
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Edited stem 1" } });
  expect(screen.getByRole("button", { name: "Import approved questions (2)" })).toBeEnabled();

  fireEvent.click(screen.getByRole("button", { name: "Import approved questions (2)" }));
  expect(await screen.findByText("Imported 2 questions; skipped 0 duplicates.")).toBeInTheDocument();
  expect(onImported).toHaveBeenCalledTimes(1);
  const commitRequest = send.mock.calls.find(([url]) => String(url).includes("/commit"))?.[1];
  const commitBody = JSON.parse(String(commitRequest?.body));
  expect(commitBody.questions.map((row: PdfImportQuestion) => [row.id, row.approved, row.correct_answer])).toEqual([
    ["1", true, ""],
    ["2", true, ""],
  ]);
});

it("shows suggested textbook sections and imports edits without reapproving questions", async () => {
  const first: PdfImportQuestion = {
    ...question("1", 1), correct_answer: "", approved: true, textbook_section_id: "b1-4.3.2",
  };
  const second: PdfImportQuestion = {
    ...question("2", 2), correct_answer: "B", approved: true, textbook_section_id: "b1-4.4.2",
  };
  const draft: PdfImportBatch = {
    id: "source-auto", created_at: 1, page_count: 2, filename: "auto.pdf", status: "draft",
    category: null, warnings: [], result: null, questions: [first, second], revision: 1, pending_count: 2, deleted_at: null,
  };
  const imported: PdfImportBatch = {
    ...draft,
    status: "imported",
    pending_count: 0,
    questions: [
      { ...first, textbook_section_id: "chemistry-b1-1.2", status: "imported", entry_id: 31 },
      { ...second, status: "imported", entry_id: 32 },
    ],
    result: { imported: 2, duplicates: 0, total: 2 },
    revision: 2,
  };
  const send = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, options) => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path.endsWith("/curriculum")) {
      const volumes = [{ id: "b1", title: "Math Volume 1", chapters: [{
        id: "b1-4", number: "4", title: "Exponents and logarithms", sections: [
          { id: "b1-4.3.2", number: "4.3.2", title: "Logarithm operations" },
          { id: "b1-4.4.2", number: "4.4.2", title: "Logarithmic functions" },
        ],
      }] }];
      return Response.json({
        edition: "High school math", volumes, subjects: [
          { id: "math", title: "Mathematics", volumes },
          { id: "chemistry", title: "Chemistry", volumes: [{
            id: "chemistry-b1", title: "Chemistry Volume 1", chapters: [{
              id: "chemistry-b1-1", number: "1", title: "Changes in matter", sections: [{
                id: "chemistry-b1-1.2", number: "2", title: "Ionic reactions",
              }],
            }],
          }] },
        ],
      });
    }
    if (path.endsWith("/commit")) return Response.json(imported);
    return Response.json(options?.method === "POST" ? draft : []);
  });
  const onImported = vi.fn();
  render(<QuestionBankPdfImport onImported={onImported} />);
  fireEvent.change(screen.getByLabelText("Choose PDF"), {
    target: { files: [new File(["test"], "auto.pdf", { type: "application/pdf" })] },
  });

  expect(await screen.findByText("Preview page 1")).toBeInTheDocument();
  fireEvent.click(await screen.findByRole("button", { name: /Assign textbook section.*Logarithm operations/ }));
  const section = screen.getByRole("group", { name: "Textbook section" });
  expect(within(section).getByRole("button", { name: "4.3.2 Logarithm operations", pressed: true })).toBeVisible();
  fireEvent.click(within(section).getByRole("button", { name: "Chemistry" }));
  fireEvent.click(within(section).getByRole("button", { name: "Chemistry Volume 1" }));
  fireEvent.click(within(section).getByRole("button", { name: "Expand or collapse 1 Changes in matter" }));
  fireEvent.click(within(section).getByRole("button", { name: "2 Ionic reactions" }));
  expect(await screen.findByRole("button", { name: /Assign textbook section.*Ionic reactions/ })).toBeVisible();
  const importButton = screen.getByRole("button", { name: "Import approved questions (2)" });
  expect(importButton).toBeEnabled();
  fireEvent.click(importButton);
  expect(await screen.findByText("Imported 2 questions; skipped 0 duplicates.")).toBeInTheDocument();
  expect(onImported).toHaveBeenCalledTimes(1);
  const request = send.mock.calls.find(([url]) => String(url).includes("/commit"))?.[1];
  expect(JSON.parse(String(request?.body)).questions.map((row: PdfImportQuestion) => row.textbook_section_id))
    .toEqual(["chemistry-b1-1.2", "b1-4.4.2"]);
});

it("rejects punctuation-only degenerate stems from approval", () => {
  expect(pdfQuestionCanBeApproved({ ...question("1", 1), question: "." }, 2)).toBe(false);
  expect(pdfQuestionCanBeApproved({ ...question("1", 1), question: "（   ）" }, 2)).toBe(false);
  expect(pdfQuestionCanBeApproved({ ...question("1", 1), question: "已知 x > 0" }, 2)).toBe(true);
});

it("shows PDF history with combined filters and access to questions by source", async () => {
  const draft: PdfImportBatch = {
    id: "draft", filename: "pending.pdf", created_at: 1, page_count: 2, status: "draft",
    category: null, warnings: [], result: null, questions: [question("1", 1)], revision: 1, pending_count: 1, deleted_at: null,
  };
  const partial: PdfImportSummary = {
    ...draft, id: "partial", filename: "Midterm.pdf", category: "Math",
    result: { imported: 3, duplicates: 1, total: 4 },
  };
  const complete: PdfImportSummary = {
    ...partial, id: "complete", filename: "Final.pdf", status: "imported", category: null, pending_count: 0,
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path.endsWith("/curriculum")) return Response.json({ edition: "", volumes: [] });
    if (path.endsWith("/draft")) return Response.json(draft);
    return Response.json([draft, partial, complete]);
  });
  const onBrowseSource = vi.fn();
  render(<QuestionBankPdfImport onImported={vi.fn()} onBrowseSource={onBrowseSource} />);

  const list = within(await screen.findByRole("list", { name: "PDF documents" }));
  expect(list.getByText("Partially imported")).toBeInTheDocument();
  expect(list.getByText("Imported")).toBeInTheDocument();
  const status = screen.getByRole("combobox", { name: "PDF import status" });
  fireEvent.change(status, { target: { value: "imported" } });
  expect(list.getByRole("button", { name: "Final.pdf" })).toBeInTheDocument();
  expect(list.queryByRole("button", { name: "Midterm.pdf" })).not.toBeInTheDocument();
  fireEvent.click(list.getByRole("button", { name: "Browse imported questions" }));
  expect(onBrowseSource).toHaveBeenCalledWith("complete");

  fireEvent.change(status, { target: { value: "" } });
  const category = screen.getByRole("combobox", { name: "Filter by PDF category" });
  fireEvent.change(category, { target: { value: "category:Math" } });
  expect(list.getByRole("button", { name: "Midterm.pdf" })).toBeInTheDocument();
  expect(list.queryByRole("button", { name: "Final.pdf" })).not.toBeInTheDocument();
  fireEvent.change(category, { target: { value: "uncategorized" } });
  const search = screen.getByRole("searchbox", { name: "Search PDFs by filename" });
  fireEvent.change(search, { target: { value: "PENDING" } });
  expect(list.getAllByRole("listitem")).toHaveLength(1);
  fireEvent.click(list.getByRole("button", { name: "pending.pdf" }));
  expect(await screen.findByText("Preview page 1")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Back to PDF documents" })); });
  expect(search).toHaveValue("PENDING");
  expect(list.getAllByRole("listitem")).toHaveLength(1);
});

it("saves a named PDF category and clears it without editing the review", async () => {
  let pdf: PdfImportSummary = {
    id: "complete", filename: "Final.pdf", created_at: 1, page_count: 2, status: "imported",
    category: null, warnings: [], result: { imported: 3, duplicates: 1, total: 4 }, revision: 2, pending_count: 0, deleted_at: null,
  };
  const send = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, options) => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path.endsWith("/curriculum")) return Response.json({ edition: "", volumes: [] });
    if (options?.method === "PATCH") {
      const { category } = JSON.parse(String(options.body));
      pdf = { ...pdf, category };
      return Response.json({ category });
    }
    return Response.json([pdf]);
  });
  const { unmount } = render(<QuestionBankPdfImport onImported={vi.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: "Change PDF category (Uncategorized)" }));
  fireEvent.change(screen.getByLabelText("PDF category"), { target: { value: "  高一数学  " } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save" })); });
  expect(screen.getByRole("button", { name: "Change PDF category (高一数学)" })).toBeInTheDocument();
  expect(send.mock.calls.find(([, options]) => options?.method === "PATCH")?.[1]?.body).toBe(JSON.stringify({ category: "高一数学" }));

  unmount();
  render(<QuestionBankPdfImport onImported={vi.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: "Change PDF category (高一数学)" }));
  fireEvent.change(screen.getByLabelText("PDF category"), { target: { value: "" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save" })); });
  expect(screen.getByRole("button", { name: "Change PDF category (Uncategorized)" })).toBeInTheDocument();
  expect(pdf.status).toBe("imported");
  expect(pdf.revision).toBe(2);
});

it("retries an uncommitted PDF from its saved document and waits for confirmation to import", async () => {
  const draft: PdfImportBatch = {
    id: "retry-draft", filename: "Retry.pdf", created_at: 1, page_count: 2, status: "draft",
    category: "Math", warnings: [], result: null, questions: [question("1", 1)], revision: 1,
    pending_count: 1, deleted_at: null,
  };
  const recognized: PdfImportBatch = {
    ...draft, revision: 3, questions: [{ ...question("2", 2), approved: true }],
  };
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  const send = vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path.endsWith("/curriculum")) return Response.json({ edition: "", volumes: [] });
    if (path.endsWith("/retry")) return Response.json({ ...draft, status: "processing", revision: 2 });
    if (path.endsWith("/retry-draft")) return Response.json(recognized);
    return Response.json([draft]);
  });
  const onImported = vi.fn();
  render(<QuestionBankPdfImport onImported={onImported} />);

  const list = within(await screen.findByRole("list", { name: "PDF documents" }));
  expect(list.getByText("Awaiting import")).toBeVisible();
  expect(list.getByText("1 to import")).toBeVisible();
  expect(list.getByRole("button", { name: "Continue review" })).toBeVisible();
  const retry = list.getByRole("button", { name: "Recognize PDF again" });
  const retries = () => send.mock.calls.filter(([url]) =>
    new URL(String(url), "http://localhost").pathname.endsWith("/retry")
  );
  fireEvent.click(retry);
  expect(retries()).toHaveLength(0);
  fireEvent.click(retry);
  expect(await screen.findByText("Preview page 2", {}, { timeout: 4500 })).toBeInTheDocument();
  expect(retries()).toHaveLength(1);
  const [request] = retries();
  expect(request?.[1]?.method).toBe("POST");
  expect(JSON.parse(String(request?.[1]?.body))).toEqual({ revision: 1 });
  expect(screen.getByRole("button", { name: "Import approved questions (1)" })).toBeEnabled();
  expect(onImported).not.toHaveBeenCalled();
  confirm.mockRestore();
});

it("moves a PDF import to Deleted after confirmation and restores it to the list", async () => {
  let document: PdfImportSummary = {
    id: "sheet", filename: "Worksheet.pdf", created_at: 1, page_count: 2, status: "draft",
    category: "Math", warnings: [], result: null, revision: 1, pending_count: 4, deleted_at: null,
  };
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  const send = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, options) => {
    const url = new URL(String(input), "http://localhost");
    if (url.pathname.endsWith("/curriculum")) return Response.json({ edition: "", volumes: [] });
    if (options?.method === "DELETE") {
      expect(url.searchParams.get("revision")).toBe("1");
      document = { ...document, deleted_at: 2, revision: 2 };
      return Response.json(document);
    }
    if (url.pathname.endsWith("/restore")) {
      expect(options?.method).toBe("POST");
      expect(url.searchParams.get("revision")).toBe("2");
      document = { ...document, deleted_at: null, revision: 3 };
      return Response.json(document);
    }
    expect(url.searchParams.get("include_deleted")).toBe("true");
    return Response.json([document]);
  });
  render(<QuestionBankPdfImport onImported={vi.fn()} />);
  const deleteButton = await screen.findByRole("button", { name: "Delete import record" });
  fireEvent.click(deleteButton);
  expect(send.mock.calls.some(([, options]) => options?.method === "DELETE")).toBe(false);
  fireEvent.click(deleteButton);
  expect(await screen.findByText("PDF import moved to Deleted.")).toBeVisible();
  expect(screen.queryByText("Worksheet.pdf")).not.toBeInTheDocument();

  const filter = screen.getByRole("combobox", { name: "PDF import status" });
  fireEvent.change(filter, { target: { value: "deleted" } });
  const list = within(await screen.findByRole("list", { name: "PDF documents" }));
  expect(list.getByText("Worksheet.pdf")).toBeVisible();
  fireEvent.click(list.getByRole("button", { name: "Restore" }));
  expect(await screen.findByText("PDF import restored.")).toBeVisible();
  fireEvent.change(filter, { target: { value: "" } });
  expect(await screen.findByRole("button", { name: "Worksheet.pdf" })).toBeVisible();
  expect(screen.getByRole("button", { name: "Change PDF category (Math)" })).toBeVisible();
  confirm.mockRestore();
});
