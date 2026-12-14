import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import QuestionBankSection from "@/components/space/question-bank/QuestionBankSection";
import QuestionPrintPreview from "@/components/space/question-bank/QuestionPrintPreview";
import { initI18n } from "@/i18n/init";
import type { NotebookEntry } from "@/lib/notebook-api";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
initI18n("en");

function question(
  id: number,
  stem: string,
  options: Record<string, string> = {},
  overrides: Partial<NotebookEntry> = {},
): NotebookEntry {
  return {
    id,
    session_id: "",
    session_title: "",
    turn_id: "",
    question_id: String(id),
    question: stem,
    question_type: "single_choice",
    options,
    correct_answer: "Private reference answer",
    explanation: "Private worked solution",
    user_answer: "Previous attempt",
    difficulty: "",
    source: "import",
    material_id: "",
    material_title: "",
    section_id: "",
    section_title: "",
    score_trend: "new",
    is_correct: false,
    resolved: false,
    bookmarked: false,
    followup_session_id: "",
    created_at: 0,
    updated_at: 0,
    ...overrides,
  };
}

it("prints only the selected worksheet and waits for original PDF illustrations", async () => {
  const source = "/api/question-notebook/practice/pdf-imports/" + "a".repeat(32) + "/excerpt/1/60/170";
  const entries = [
    question(1, "Unselected question"),
    question(2, "Incomplete text\n\n![Original PDF question](" + source + ")", {
      A: "Duplicate OCR option",
      B: "",
    }),
    question(3, "Find the value of $\\frac{1}{2}$.", {
      B: "Two",
      A: "One half",
      C: "   ",
    }),
  ];
  vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path.endsWith("/entries")) return Response.json({ items: entries, total: entries.length });
    if (path.endsWith("/curriculum")) return Response.json({ edition: "", volumes: [] });
    return Response.json([]);
  });
  const print = vi.spyOn(window, "print").mockImplementation(() => {});

  render(<QuestionBankSection embedded />);
  const selections = await screen.findAllByRole("checkbox", { name: "Select" });
  expect(screen.queryByRole("button", { name: "Print selected questions" })).not.toBeInTheDocument();
  fireEvent.click(selections[1]);
  fireEvent.click(selections[2]);
  fireEvent.click(screen.getByRole("button", { name: "Print selected questions" }));

  const dialog = await screen.findByRole("dialog", { name: "Print selected questions" });
  const preview = within(dialog);
  const image = preview.getByRole("img", { name: "Original PDF question" });
  const printButton = preview.getByRole("button", { name: "Print / PDF" });
  expect(image).toHaveAttribute("src", expect.stringContaining(source));
  expect(dialog.querySelector(".katex")).toBeInTheDocument();
  expect(preview.getByText("One half")).toBeInTheDocument();
  expect(preview.queryByText("C.")).not.toBeInTheDocument();
  expect(dialog.textContent?.indexOf("A.")).toBeLessThan(dialog.textContent?.indexOf("B.") ?? -1);
  expect(dialog).not.toHaveTextContent(
    /Unselected question|Incomplete text|Duplicate OCR option|Private reference answer|Private worked solution|Previous attempt/,
  );
  expect(printButton).toBeDisabled();

  Object.defineProperties(image, {
    complete: { value: true },
    naturalWidth: { value: 400 },
  });
  fireEvent.load(image);
  await waitFor(() => expect(printButton).toBeEnabled());
  fireEvent.click(printButton);
  expect(print).toHaveBeenCalledOnce();

  fireEvent.click(preview.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog", { name: "Print selected questions" })).not.toBeInTheDocument();
  expect(selections[1]).toBeChecked();
  expect(selections[2]).toBeChecked();
});

it("shows an unavailable figure before allowing the visible worksheet to print", async () => {
  render(
    <QuestionPrintPreview
      entries={[question(1, "Read the figure.\n\n![Example figure](/missing-diagram.png)")]}
      onClose={vi.fn()}
    />,
  );
  const image = screen.getByRole("img", { name: "Example figure" });
  Object.defineProperty(image, "complete", { value: true });
  fireEvent.error(image);
  expect(await screen.findByText(/Some images or fonts are unavailable/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Print / PDF" })).toBeEnabled();
});

it("can print only the answers and explanations", async () => {
  const printed = vi.spyOn(window, "print").mockImplementation(() => {});
  render(
    <QuestionPrintPreview
      entries={[
        question(1, "Find the value of $x$.", { A: "One", B: "Two" }, {
          correct_answer: "A",
          explanation: "Set the two sides equal.",
        }),
      ]}
      onClose={vi.fn()}
    />,
  );

  fireEvent.click(screen.getByRole("button", { name: "Solutions" }));

  const solutions = screen.getByRole("dialog", { name: "Print solutions" });
  expect(solutions).toHaveTextContent("Answer and explanation");
  expect(solutions).toHaveTextContent("Set the two sides equal.");
  // The questions worksheet is a separate sheet now.
  expect(solutions).not.toHaveTextContent("Find the value of");
  expect(
    within(solutions).queryByRole("checkbox", { name: "Include answers and explanations" }),
  ).not.toBeInTheDocument();
  const print = within(solutions).getByRole("button", { name: "Print / PDF" });
  await waitFor(() => expect(print).toBeEnabled());
  fireEvent.click(print);
  expect(printed).toHaveBeenCalledOnce();
});

it("can append an answer key and waits for solution illustrations without exposing user attempts", async () => {
  const solutionSource =
    "/api/question-notebook/practice/pdf-imports/" + "b".repeat(32) + "/excerpt/2/80/220";
  render(
    <QuestionPrintPreview
      entries={[
        question(
          1,
          "Write a function that doubles `x`.",
          {},
          {
            question_type: "coding",
            correct_answer: "def double(x):\n    return x * 2",
            explanation: "Incomplete solution OCR\n\n![Original PDF solution](" + solutionSource + ")",
            user_answer: "Previous wrong attempt",
          },
        ),
      ]}
      onClose={vi.fn()}
    />,
  );

  const dialog = screen.getByRole("dialog", { name: "Print selected questions" });
  const preview = within(dialog);
  const printButton = preview.getByRole("button", { name: "Print / PDF" });
  expect(printButton).toBeEnabled();
  expect(dialog).not.toHaveTextContent(/def double|Previous wrong attempt/);

  const toggle = preview.getByRole("checkbox", { name: "Include answers and explanations" });
  fireEvent.click(toggle);

  expect(preview.getByRole("heading", { name: "Answer and explanation" })).toBeInTheDocument();
  expect(dialog.querySelector("pre code")).toHaveTextContent("def double(x):");
  expect(dialog).not.toHaveTextContent(/Incomplete solution OCR|Previous wrong attempt/);

  const solutionImage = preview.getByRole("img", { name: "Original PDF solution" });
  expect(solutionImage).toHaveAttribute("src", expect.stringContaining(solutionSource));
  expect(printButton).toBeDisabled();

  Object.defineProperties(solutionImage, {
    complete: { value: true },
    naturalWidth: { value: 500 },
  });
  fireEvent.load(solutionImage);
  await waitFor(() => expect(printButton).toBeEnabled());

  fireEvent.click(toggle);
  expect(preview.queryByRole("heading", { name: "Answer and explanation" })).not.toBeInTheDocument();
  expect(printButton).toBeEnabled();
});

it("exports only the ordered preview ids and scores, and handles a failed export", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(
    Response.json({ detail: "Question removed" }, { status: 404 }),
  );
  try {
    const entries = [{ ...question(7, "Second"), points: 3 }, question(2, "First")];
    render(<QuestionPrintPreview entries={entries} worksheetTitle="Geometry" onClose={vi.fn()} />);
    fireEvent.change(screen.getByRole("combobox", { name: "Export format" }), { target: { value: "anki" } });
    fireEvent.click(screen.getByRole("button", { name: "Export" }));
    await screen.findByText("Question removed");
    const request = fetch.mock.calls.find(([url]) => String(url).includes("/practice/export"));
    expect(JSON.parse(String(request?.[1]?.body))).toEqual({
      format: "anki", language: "en", name: "Geometry", items: [{ entry_id: 7, points: 3 }, { entry_id: 2 }],
    });
    expect(screen.getByRole("button", { name: "Export" })).toBeEnabled();
  } finally {
    fetch.mockRestore();
  }
});
