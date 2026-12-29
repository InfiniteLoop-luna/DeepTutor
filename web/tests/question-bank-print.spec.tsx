import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import QuestionBankSection from "@/components/space/question-bank/QuestionBankSection";
import QuestionPrintPreview from "@/components/space/question-bank/QuestionPrintPreview";
import { initI18n } from "@/i18n/init";
import { practiceMarkdown } from "@/lib/practice-content";
import type { NotebookEntry } from "@/lib/notebook-api";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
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

it("renders every formula after a split inequality in an imported solution", () => {
  const explanation = String.raw`设 $A(x_1,2^{x_1})$、$B(x_2,2^{x_2})$，**且 $$x_1$
$e x_2$$。两点到直线$$y=\frac12$$的距离相等, 故$$|2^{x_1}-\frac12|=|2^{x_2}-\frac12|$$。因$$2^{x_1}\ne 2^{x_2}$$, 只能有$$2^{x_1}+2^{x_2}=1$$。令$$a=2^{x_1}>0$$,$$b=2^{x_2}>0$$, 则$$a+b=1$$**且$a\ne b$, 所以$$0<ab<\frac14$$。于是$$x_1+x_2=\log_2 a+\log_2 b=\log_2(ab)$$。当$$ab\to0^+$$时,$$x_1+x_2\to-\infty$$；而$$ab<\frac14$$, 故$$x_1+x_2<\log_2\frac14=-2$$, 且$-2$取不到。因此取值范围为$(-\infty,-2)$，选 $B$。`;
  render(<QuestionPrintPreview initialMode="solutions" entries={[question(1, "Find the range", {}, { explanation })]} onClose={vi.fn()} />);
  const dialog = screen.getByRole("dialog");
  const formulas = Array.from(dialog.querySelectorAll(".katex annotation"), node => node.textContent);
  expect(formulas).toEqual([
    "A(x_1,2^{x_1})", "B(x_2,2^{x_2})", "x_1\\ne x_2", "y=\\frac12",
    "|2^{x_1}-\\frac12|=|2^{x_2}-\\frac12|", "2^{x_1}\\ne 2^{x_2}",
    "2^{x_1}+2^{x_2}=1", "a=2^{x_1}>0", "b=2^{x_2}>0", "a+b=1", "a\\ne b",
    "0<ab<\\frac14", "x_1+x_2=\\log_2 a+\\log_2 b=\\log_2(ab)", "ab\\to0^+",
    "x_1+x_2\\to-\\infty", "ab<\\frac14", "x_1+x_2<\\log_2\\frac14=-2",
    "-2", "(-\\infty,-2)", "B",
  ]);
  expect(dialog.querySelector(".katex-error")).toBeNull();
  expect(dialog.textContent).not.toMatch(/\$|\*\*/);
});

it("limits comparison repair to broken inline math outside code", () => {
  expect(practiceMarkdown("$a\neq b$")).toBe("$a\\neq b$");
  const unchanged = "$x$\n$e y$\n$$x\ne y$$\n\n```text\n$x\ne y$\n```\n\n$x$**结论**";
  expect(practiceMarkdown(unchanged)).toBe(unchanged);
});

it("shows a three-state page checkbox before any selection and resets it on pagination", async () => {
  const practice = vi.fn();
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
    const url = new URL(String(input), "http://localhost");
    if (url.pathname.endsWith("/entries")) {
      const items = url.searchParams.get("offset") === "60"
        ? [question(61, "Last question")]
        : [question(3, "Third"), question(1, "First")];
      return Response.json({ items, total: 61 });
    }
    if (url.pathname.endsWith("/curriculum")) return Response.json({ edition: "", volumes: [] });
    return Response.json([]);
  });
  try {
    render(<QuestionBankSection embedded onPractice={practice} />);
    const selectPage = await screen.findByRole("checkbox", { name: "Select all on this page" });
    expect(selectPage).not.toBeChecked();
    expect(screen.getByText("0 of 2 selected")).toBeVisible();
    const rows = screen.getAllByRole("checkbox", { name: "Select" });
    fireEvent.click(rows[0]);
    expect(selectPage).toBePartiallyChecked();
    fireEvent.click(selectPage);
    expect(selectPage).toBeChecked();
    rows.forEach(row => expect(row).toBeChecked());
    expect(screen.getByText("2 of 2 selected")).toBeVisible();
    expect(screen.getByRole("button", { name: "Print selected questions" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Practice selected (2)" }));
    expect(practice).toHaveBeenCalledWith([3, 1]);
    fireEvent.click(selectPage);
    rows.forEach(row => expect(row).not.toBeChecked());
    expect(screen.queryByRole("button", { name: "Print selected questions" })).toBeNull();
    fireEvent.click(screen.getByText("Select all on this page"));
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(await screen.findByText("0 of 1 selected")).toBeVisible();
    expect(screen.getByRole("checkbox", { name: "Select all on this page" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Select" })).not.toBeChecked();
  } finally {
    fetch.mockRestore();
  }
});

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

it("fills missing explanations before printing, preserves order and retries just the failures", async () => {
  const entries = [
    question(5, "First", {}, { explanation: "N/A" }),
    question(6, "Second"),
    question(7, "Third", {}, { explanation: "" }),
  ];
  let finish!: (response: Response) => void;
  const slow = new Promise<Response>(resolve => { finish = resolve; });
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockImplementationOnce(() => slow)
    .mockResolvedValueOnce(Response.json({ detail: "Unavailable" }, { status: 502 }))
    .mockResolvedValueOnce(Response.json({ question: "Third", explanation: "Final explanation." }));
  const onSaved = vi.fn();
  try {
    render(<QuestionPrintPreview entries={entries} onClose={vi.fn()} onSaved={onSaved} />);
    expect(fetch).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Solutions" }));
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(String(fetch.mock.calls[0][0])).toContain("/entries/5/explanation");
    expect(String(fetch.mock.calls[1][0])).toContain("/entries/7/explanation");
    expect(screen.queryByText("N/A")).not.toBeInTheDocument();
    const print = screen.getByRole("button", { name: "Print / PDF" });
    expect(print).toBeDisabled();
    expect(screen.getByRole("button", { name: "Export" })).toBeDisabled();
    finish(Response.json({ question: "First", explanation: "Use $x=2$." }));
    expect(await screen.findByText(/Missing explanations for questions 3/)).toBeInTheDocument();
    expect(screen.getByText("Private worked solution")).toBeInTheDocument();
    expect(document.querySelector(".katex")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Final explanation.")).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledTimes(3);
    expect(String(fetch.mock.calls[2][0])).toContain("/entries/7/explanation");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await waitFor(() => expect(print).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Questions" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Include answers and explanations" }));
    expect(fetch).toHaveBeenCalledTimes(3);
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(onSaved).toHaveBeenCalledOnce();
  } finally {
    fetch.mockRestore();
  }
});

it("handles an empty answer key without sending unsaved variant positions to the bank", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
    Response.json({ question: "No key", explanation: "Calculate the product." }),
  );
  const entries = [question(1, "No key", {}, { explanation: "", correct_answer: "" })];
  try {
    const view = render(<QuestionPrintPreview entries={entries} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole("checkbox", { name: "Include answers and explanations" }));
    expect(await screen.findByText("Calculate the product.")).toBeInTheDocument();
    view.unmount();
    render(<QuestionPrintPreview entries={entries} studyGuide={{}} initialMode="solutions" onClose={vi.fn()} />);
    expect(fetch).toHaveBeenCalledTimes(1);
  } finally {
    fetch.mockRestore();
  }
});

it("completes the saved explanations before requesting the downloadable answer key", async () => {
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ question: "Compute", explanation: "Add the terms." }))
    .mockResolvedValueOnce(Response.json({ detail: "Export requested" }, { status: 404 }));
  try {
    const entries = [question(4, "Compute", {}, { explanation: "题源：期末练习" })];
    render(<QuestionPrintPreview entries={entries} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Export" }));
    await screen.findByText("Export requested");
    expect(String(fetch.mock.calls[0][0])).toContain("/entries/4/explanation");
    expect(String(fetch.mock.calls[1][0])).toContain("/practice/export");
    expect(screen.queryByText("Add the terms.")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Solutions" }));
    expect(screen.getByText("Add the terms.")).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledTimes(2);
  } finally {
    fetch.mockRestore();
  }
});
