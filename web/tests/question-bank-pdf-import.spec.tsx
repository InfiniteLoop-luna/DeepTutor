import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import QuestionBankPdfImport from "@/components/space/question-bank/QuestionBankPdfImport";
import PdfQuestionEditor, { pdfQuestionCanBeApproved } from "@/components/space/question-bank/PdfQuestionEditor";
import { initI18n } from "@/i18n/init";
import { mergeCompletedAnalysis, type PdfImportBatch, type PdfImportQuestion, type PdfImportSummary } from "@/lib/question-bank-pdf-api";

vi.mock("@/components/space/question-bank/PdfImportPreview", async importOriginal => {
  const { default: Preview } = await importOriginal<typeof import("@/components/space/question-bank/PdfImportPreview")>();
  return {
    default: (props: React.ComponentProps<typeof Preview>) => props.photoSourceId
      ? <Preview {...props} />
      : <span>{`Preview page ${props.page}`}</span>,
  };
});

initI18n("en");

function question(id: string, page: number): PdfImportQuestion {
  return {
    id, page, end_page: page, number: id, question: `Question ${id}`, correct_answer: "42",
    question_type: "short_answer", options: {}, explanation: "", difficulty: "", tags: [],
    textbook_section_id: "", approved: false, status: "pending", entry_id: null,
  };
}

it("merges background answers while preserving approval, edited stems and manually added questions", () => {
  const rows = [question("1", 1), question("2", 1)];
  const base: PdfImportBatch = {
    id: "analysis", source_kind: "photo", filename: "page.png", page_count: 1,
    created_at: 1, category: null, pending_count: 2, status: "draft", revision: 2,
    analysis_pending: true, questions: rows, warnings: [], result: null,
  };
  const latest = { ...base, revision: 3, analysis_pending: false,
    questions: rows.map(q => ({ ...q, ai_judgment: "Check step 2" })),
  };
  const added = question("3", 1);
  const local = { ...base, questions: [{ ...rows[0], approved: true }, { ...rows[1], question: "New stem" }, added] };
  const merged = mergeCompletedAnalysis(base, local, latest);
  expect(merged?.revision).toBe(3);
  expect(merged?.questions[0]).toMatchObject({ approved: true, ai_judgment: "Check step 2" });
  expect(merged?.questions[1]).toEqual(local.questions[1]);
  expect(merged?.questions[2]).toEqual(added);
  expect(mergeCompletedAnalysis(base, local, { ...latest, revision: 4 })).toBeNull();
});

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
    id: "source", source_kind: "pdf", created_at: 1, page_count: 4, filename: "paper.pdf", status: "draft",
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
  expect(await screen.findByText("Draft saved")).toBeInTheDocument();
  const saveRequest = send.mock.calls.find(([, options]) => options?.method === "PUT")?.[1];
  const saveBody = JSON.parse(String(saveRequest?.body));
  expect(saveBody.questions).toHaveLength(1);
  expect(saveBody.questions[0]).toMatchObject({ id: second.id, correct_answer: "43", approved: false });
});

it("uploads ordered photos, previews the source, and requires approval before import", async () => {
  const row = { ...question("1", 2), question: "A question from the second photo", correct_answer: "" };
  const draft: PdfImportBatch = {
    id: "photo-batch", source_kind: "photo", filename: "one.jpg", created_at: 1, page_count: 2,
    status: "draft", category: null, warnings: [], result: null, questions: [row], revision: 1,
    pending_count: 1, deleted_at: null,
  };
  const saved: PdfImportBatch = {
    ...draft, status: "imported", revision: 2, pending_count: 0,
    result: { imported: 1, duplicates: 0, total: 1 },
    questions: [{ ...row, status: "imported", entry_id: 10, approved: true }],
  };
  const send = vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path.endsWith("/curriculum")) return Response.json({ edition: "", volumes: [] });
    if (path.endsWith("/photos")) return Response.json(draft);
    if (path.endsWith("/commit")) return Response.json(saved);
    return Response.json([]);
  });
  const onImported = vi.fn();
  render(<QuestionBankPdfImport onImported={onImported} />);
  fireEvent.change(screen.getByLabelText("Choose question photos"), { target: { files: [
    new File(["one"], "one.jpg", { type: "image/jpeg" }),
    new File(["two"], "two.png", { type: "image/png" }),
  ] } });
  expect(await screen.findByRole("img", { name: "Photo 2" })).toHaveAttribute("src", expect.stringContaining("/photo-batch/photo/2"));
  const request = send.mock.calls.find(([url]) => String(url).includes("/photos?"))?.[1];
  expect(request?.method).toBe("POST");
  expect((request?.body as FormData).getAll("files").map(file => (file as File).name)).toEqual(["one.jpg", "two.png"]);
  expect(screen.getByRole("button", { name: "Import approved questions (0)" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Previous photo" }));
  expect(screen.getByRole("link", { name: "Open original photo" })).toHaveAttribute("href", expect.stringContaining("/photo-batch/photo/1"));
  fireEvent.click(screen.getByRole("button", { name: "Approve question" }));
  fireEvent.click(screen.getByRole("button", { name: "Import approved questions (1)" }));
  expect(await screen.findByText("Imported 1 questions; skipped 0 duplicates.")).toBeInTheDocument();
  expect(onImported).toHaveBeenCalledTimes(1);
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
    id: "source-empty", source_kind: "pdf", created_at: 1, page_count: 2, filename: "no-ans.pdf", status: "draft",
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

it("pastes a screenshot into the mistakes workflow and only starts local OCR after confirmation", async () => {
  const photo = new File(["page"], "worksheet.png", { type: "image/png" });
  const draft: PdfImportBatch = {
    id: "source", source_kind: "photo", page_count: 1, created_at: 1, filename: photo.name,
    target: "mistakes", filter_mode: "all_as_mistakes", auto_solve: false, status: "needs_vision",
    category: null, revision: 1, pending_count: 0, warnings: [], result: null, questions: [],
  };
  const send = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, options) => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path.endsWith("/curriculum")) return Response.json({ edition: "", volumes: [] });
    if (path.endsWith("/retry")) return Response.json({ ...draft, status: "draft", questions: [question("1", 1)] });
    return Response.json(options?.method === "POST" ? draft : []);
  });
  render(<QuestionBankPdfImport initialTarget="mistakes" onImported={vi.fn()} />);
  fireEvent.change(screen.getByRole("combobox", { name: "Select mistakes" }), { target: { value: "all_as_mistakes" } });
  fireEvent.click(screen.getByLabelText("Fill missing answers and diagnose mistakes with AI"));
  fireEvent.paste(window, { clipboardData: { items: [{ kind: "file", type: photo.type, getAsFile: () => photo }] } });
  expect(await screen.findByRole("link", { name: "Configure vision model" })).toBeVisible();
  const upload = send.mock.calls.find(([url]) => String(url).includes("/photos?"))?.[1]?.body as FormData;
  expect([upload.get("target"), upload.get("filter_mode"), upload.get("auto_solve")]).toEqual(["mistakes", "all_as_mistakes", "false"]);
  expect(send.mock.calls.some(([url]) => String(url).includes("/retry"))).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: /Quick local recognition/ }));
  expect(await screen.findByLabelText("Original incorrect answer")).toBeVisible();
  const retry = send.mock.calls.find(([url]) => String(url).includes("/retry"))?.[1];
  expect(JSON.parse(String(retry?.body))).toMatchObject({ revision: 1, use_ocr_fallback: true, filter_mode: "all_as_mistakes", auto_solve: false });
});

it("recalculates the edited question while preserving edits to a different question", async () => {
  const rows: PdfImportQuestion[] = [
    { ...question("1", 1), approved: true, user_answer: "A", answer_source: "photo", mark_status: "partial", answer_crop: [20, 30, 400, 550] },
    { ...question("2", 1), mark_status: "unmarked" },
  ];
  const draft: PdfImportBatch = {
    id: "source-solve", source_kind: "photo", page_count: 1, created_at: 1, filename: "worksheet.png",
    target: "mistakes", filter_mode: "by_marks", auto_solve: true, status: "draft",
    category: null, revision: 1, pending_count: 2, warnings: [], result: null, questions: rows,
  };
  let finish!: (response: Response) => void;
  const send = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, options) => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path.endsWith("/curriculum")) return Response.json({ edition: "", volumes: [] });
    if (path.endsWith("/solve")) return new Promise(resolve => { finish = resolve; });
    return Response.json(options?.method ? draft : []);
  });
  render(<QuestionBankPdfImport initialTarget="mistakes" onImported={vi.fn()} />);
  fireEvent.change(screen.getByLabelText("Choose question photos"), { target: { files: [new File(["x"], "p.png", { type: "image/png" })] } });
  expect(await screen.findByText("From original image")).toBeVisible();
  expect(screen.getByRole("img", { name: "Original handwritten work" })).toHaveAttribute("src", expect.stringContaining("/crop/1/20/30/400/550"));
  fireEvent.click(screen.getByRole("button", { name: "Select question figure" }));
  const overlay = screen.getByRole("img", { name: "Photo 1" }).nextElementSibling as HTMLDivElement;
  vi.spyOn(overlay, "getBoundingClientRect").mockReturnValue(new DOMRect(10, 20, 200, 400));
  overlay.setPointerCapture = vi.fn();
  function dragPoint(type: string, clientX: number, clientY: number) {
    fireEvent(overlay, Object.assign(new MouseEvent(type, { bubbles: true, clientX, clientY }), { pointerId: 1, isPrimary: true }));
  }
  dragPoint("pointerdown", 160, 320);
  dragPoint("pointerup", 60, 120);
  expect(screen.getByRole("img", { name: "Question figure" })).toHaveAttribute("src", expect.stringContaining("/crop/1/250/250/750/750"));
  fireEvent.change(screen.getByLabelText("Original incorrect answer"), { target: { value: "x = 5" } });
  fireEvent.click(screen.getByRole("button", { name: "Recalculate answer and diagnosis" }));
  const sent = send.mock.calls.find(([url]) => String(url).includes("/questions/1/solve"))?.[1];
  expect(JSON.parse(String(sent?.body))).toMatchObject({ user_answer: "x = 5", id: "1", figure_crop: [250, 250, 750, 750] });
  fireEvent.change(screen.getByLabelText("Select a question to review"), { target: { value: "2" } });
  fireEvent.change(screen.getByLabelText("Original incorrect answer"), { target: { value: "my second answer" } });
  await act(async () => finish(Response.json({ ...rows[0], explanation: "Recomputed", explanation_source: "ai", ai_judgment: "Sign error", error_causes: ["calculation_slip"] })));
  expect(screen.getByLabelText("Original incorrect answer")).toHaveValue("my second answer");
  fireEvent.change(screen.getByLabelText("Select a question to review"), { target: { value: "1" } });
  expect(screen.getByLabelText("Mistake diagnosis")).toHaveValue("Sign error");
  expect(screen.getByRole("button", { name: "Calculation Slip" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByText("AI estimate · Please verify")).toBeVisible();
});

it("shows suggested textbook sections and imports edits without reapproving questions", async () => {
  const first: PdfImportQuestion = {
    ...question("1", 1), correct_answer: "", approved: true, textbook_section_id: "b1-4.3.2",
  };
  const second: PdfImportQuestion = {
    ...question("2", 2), correct_answer: "B", approved: true, textbook_section_id: "b1-4.4.2",
  };
  const draft: PdfImportBatch = {
    id: "source-auto", source_kind: "pdf", created_at: 1, page_count: 2, filename: "auto.pdf", status: "draft",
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
    id: "draft", source_kind: "pdf", filename: "pending.pdf", created_at: 1, page_count: 2, status: "draft",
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

  const list = within(await screen.findByRole("list", { name: "Saved imports" }));
  expect(list.getByText("Partially imported")).toBeInTheDocument();
  expect(list.getByText("Imported")).toBeInTheDocument();
  const status = screen.getByRole("combobox", { name: "Import status" });
  fireEvent.change(status, { target: { value: "imported" } });
  expect(list.getByRole("button", { name: "Final.pdf" })).toBeInTheDocument();
  expect(list.queryByRole("button", { name: "Midterm.pdf" })).not.toBeInTheDocument();
  fireEvent.click(list.getByRole("button", { name: "Browse imported questions" }));
  expect(onBrowseSource).toHaveBeenCalledWith("complete");

  fireEvent.change(status, { target: { value: "" } });
  const category = screen.getByRole("combobox", { name: "Filter by source category" });
  fireEvent.change(category, { target: { value: "category:Math" } });
  expect(list.getByRole("button", { name: "Midterm.pdf" })).toBeInTheDocument();
  expect(list.queryByRole("button", { name: "Final.pdf" })).not.toBeInTheDocument();
  fireEvent.change(category, { target: { value: "uncategorized" } });
  const search = screen.getByRole("searchbox", { name: "Search source filenames" });
  fireEvent.change(search, { target: { value: "PENDING" } });
  expect(list.getAllByRole("listitem")).toHaveLength(1);
  fireEvent.click(list.getByRole("button", { name: "pending.pdf" }));
  expect(await screen.findByText("Preview page 1")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Back to sources" })); });
  expect(search).toHaveValue("PENDING");
  expect(list.getAllByRole("listitem")).toHaveLength(1);
});

it("lists every photo of a multi-photo import", async () => {
  const batch: PdfImportSummary = {
    id: "photos", source_kind: "photo", filename: "one.jpg", created_at: 1, page_count: 3,
    status: "imported", category: null, warnings: [], result: { imported: 2, duplicates: 0, total: 2 },
    revision: 2, pending_count: 0, deleted_at: null,
    photo_filenames: ["one.jpg", "two.jpg", "three.jpg"],
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path.endsWith("/curriculum")) return Response.json({ edition: "", volumes: [] });
    return Response.json([batch]);
  });
  render(<QuestionBankPdfImport onImported={vi.fn()} />);

  const list = within(await screen.findByRole("list", { name: "Saved imports" }));
  expect(list.getByRole("button", { name: "one.jpg · two.jpg · three.jpg" })).toBeInTheDocument();
  const search = screen.getByRole("searchbox", { name: "Search source filenames" });
  fireEvent.change(search, { target: { value: "two" } });
  expect(list.getByRole("listitem")).toBeInTheDocument();
});

it("saves a named PDF category and clears it without editing the review", async () => {
  let pdf: PdfImportSummary = {
    id: "complete", source_kind: "pdf", filename: "Final.pdf", created_at: 1, page_count: 2, status: "imported",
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
  fireEvent.click(await screen.findByRole("button", { name: "Change source category (Uncategorized)" }));
  fireEvent.change(screen.getByLabelText("Source category"), { target: { value: "  高一数学  " } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save" })); });
  expect(screen.getByRole("button", { name: "Change source category (高一数学)" })).toBeInTheDocument();
  expect(send.mock.calls.find(([, options]) => options?.method === "PATCH")?.[1]?.body).toBe(JSON.stringify({ category: "高一数学" }));

  unmount();
  render(<QuestionBankPdfImport onImported={vi.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: "Change source category (高一数学)" }));
  fireEvent.change(screen.getByLabelText("Source category"), { target: { value: "" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save" })); });
  expect(screen.getByRole("button", { name: "Change source category (Uncategorized)" })).toBeInTheDocument();
  expect(pdf.status).toBe("imported");
  expect(pdf.revision).toBe(2);
});

it("retries an uncommitted PDF from its saved document and waits for confirmation to import", async () => {
  const draft: PdfImportBatch = {
    id: "retry-draft", source_kind: "pdf", filename: "Retry.pdf", created_at: 1, page_count: 2, status: "draft",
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

  const list = within(await screen.findByRole("list", { name: "Saved imports" }));
  expect(list.getByText("Awaiting import")).toBeVisible();
  expect(list.getByText("1 to import")).toBeVisible();
  expect(list.getByRole("button", { name: "Continue review" })).toBeVisible();
  const retry = list.getByRole("button", { name: "Recognize again" });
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
    id: "sheet", source_kind: "pdf", filename: "Worksheet.pdf", created_at: 1, page_count: 2, status: "draft",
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
  expect(await screen.findByText("Import moved to Deleted.")).toBeVisible();
  expect(screen.queryByText("Worksheet.pdf")).not.toBeInTheDocument();

  const filter = screen.getByRole("combobox", { name: "Import status" });
  fireEvent.change(filter, { target: { value: "deleted" } });
  const list = within(await screen.findByRole("list", { name: "Saved imports" }));
  expect(list.getByText("Worksheet.pdf")).toBeVisible();
  fireEvent.click(list.getByRole("button", { name: "Restore" }));
  expect(await screen.findByText("Import restored.")).toBeVisible();
  fireEvent.change(filter, { target: { value: "" } });
  expect(await screen.findByRole("button", { name: "Worksheet.pdf" })).toBeVisible();
  expect(screen.getByRole("button", { name: "Change source category (Math)" })).toBeVisible();
  confirm.mockRestore();
});

it("allows re-cropping or removing a question figure on an already imported entry", async () => {
  const QuestionEntryEditor = (await import("@/components/space/question-bank/QuestionEntryEditor")).default;
  const docId = "691317439ebc48e8a2dbb50abf0f3fdb";
  const initialQuestion =
    `如图所示，四个大灯笼处于静止状态。\n\n![Question figure](/api/question-notebook/practice/pdf-imports/${docId}/crop/1/668/72/728/158)`;
  const onSavePatch = vi.fn().mockResolvedValue(true);

  render(
    <QuestionEntryEditor
      question={initialQuestion}
      entry={{
        id: 599,
        session_id: "s1",
        session_title: "",
        turn_id: "",
        question_id: "q-599",
        source: "import",
        material_id: "",
        material_title: "",
        section_id: "",
        section_title: "",
        followup_session_id: "",
        assessment_type: "quiz",
        question: initialQuestion,
        question_type: "single_choice",
        options: { A: "1", B: "2" },
        correct_answer: "A",
        user_answer: "B",
        result: "incorrect",
        is_correct: false,
        explanation: "",
        ai_judgment: "",
        error_causes: [],
        difficulty: "medium",
        bookmarked: false,
        resolved: false,
        attempt_count: 1,
        score_trend: "new",
        created_at: 1,
        updated_at: 1,
        pdf_sources: [
          {
            document_id: docId,
            filename: "image00010.jpg",
            page: 1,
            end_page: 1,
            number: "12",
            source_kind: "photo",
          },
        ],
      }}
      onClose={vi.fn()}
      onSavePatch={onSavePatch}
    />,
  );

  fireEvent.click(screen.getByRole("button", { name: "Re-crop figure from original" }));
  const overlay = screen.getByRole("application", { name: "Select question figure" });
  vi.spyOn(overlay, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 200, 400));
  overlay.setPointerCapture = vi.fn();
  fireEvent(
    overlay,
    Object.assign(new MouseEvent("pointerdown", { bubbles: true, clientX: 120, clientY: 40 }), {
      pointerId: 1,
      isPrimary: true,
    }),
  );
  fireEvent(
    overlay,
    Object.assign(new MouseEvent("pointerup", { bubbles: true, clientX: 160, clientY: 120 }), {
      pointerId: 1,
      isPrimary: true,
    }),
  );

  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  });
  expect(onSavePatch).toHaveBeenCalledWith({
    question: expect.stringContaining(`/crop/1/600/100/800/300`),
  });
});
