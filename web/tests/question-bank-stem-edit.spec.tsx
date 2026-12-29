import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import QuestionBankSection from "@/components/space/question-bank/QuestionBankSection";
import { initI18n } from "@/i18n/init";
import type { NotebookEntry } from "@/lib/notebook-api";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
initI18n("en");

const PREFIX = "/api/question-notebook";

function entry(id: number, stem: string, overrides: Partial<NotebookEntry> = {}): NotebookEntry {
  return {
    id,
    session_id: "",
    session_title: "",
    turn_id: "",
    question_id: String(id),
    question: stem,
    question_type: "short",
    options: {},
    correct_answer: "A reference answer",
    explanation: "",
    user_answer: "A previous answer",
    difficulty: "",
    source: "import",
    material_id: "",
    material_title: "",
    section_id: "",
    section_title: "",
    score_trend: "new",
    result: "incorrect",
    is_correct: false,
    resolved: false,
    bookmarked: false,
    followup_session_id: "",
    created_at: 100,
    updated_at: 100,
    ...overrides,
  };
}

/** Serve the bank endpoints and record every PATCH sent by the editor. */
function mockBank(initial: NotebookEntry[]) {
  const state = {
    entries: initial,
    patches: [] as { path: string; body: Record<string, unknown> }[],
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(String(input), "http://localhost");
    const path = url.pathname;
    if (path.endsWith("/entries")) {
      return Response.json({ items: state.entries, total: state.entries.length });
    }
    if (path.endsWith("/curriculum")) {
      return Response.json({ edition: "", volumes: [] });
    }
    if (path.endsWith("/stats")) {
      return Response.json({
        total: state.entries.length,
        wrong: state.entries.length,
        unresolved: state.entries.length,
        bookmarked: 0,
        uncategorized: state.entries.length,
      });
    }
    if (path.endsWith("/categories") || path.endsWith("/materials")) {
      return Response.json([]);
    }
    if (init?.method === "PATCH" && path.includes("/entries/")) {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      state.patches.push({ path, body });
      state.entries = state.entries.map(item =>
        item.id === Number(path.split("/").at(-1))
          ? { ...item, question: String(body.question ?? item.question) }
          : item,
      );
      return Response.json({ updated: true, id: Number(path.split("/").at(-1)) });
    }
    return Response.json({});
  });
  return state;
}

it("edits a stem in place and keeps the same bank row", async () => {
  const state = mockBank([entry(7, "Old stem?")]);
  render(<QuestionBankSection embedded />);

  const edit = await screen.findByRole("button", { name: "Edit question stem" });
  fireEvent.click(edit);

  const dialog = await screen.findByRole("dialog", { name: "Edit question stem" });
  expect(within(dialog).getByText(/stay unchanged/)).toBeInTheDocument();
  const textarea = within(dialog).getByRole("textbox", { name: "Question" }) as HTMLTextAreaElement;
  expect(textarea.value).toBe("Old stem?");

  fireEvent.change(textarea, { target: { value: "  Corrected stem with $x^2$?  " } });
  const save = within(dialog).getByRole("button", { name: "Save changes" });
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save);

  await waitFor(() => expect(state.patches).toHaveLength(1));
  expect(state.patches[0].path).toBe(`${PREFIX}/entries/7`);
  expect(state.patches[0].body).toEqual({ question: "Corrected stem with $x^2$?" });
  await waitFor(() =>
    expect(screen.queryByRole("dialog", { name: "Edit question stem" })).not.toBeInTheDocument(),
  );
  await waitFor(() =>
    expect(screen.getByTestId("question-stem")).toHaveTextContent("Corrected stem with"),
  );
});

it("refuses to save an empty stem", async () => {
  const state = mockBank([entry(8, "A readable stem")]);
  render(<QuestionBankSection embedded />);

  fireEvent.click(await screen.findByRole("button", { name: "Edit question stem" }));
  const dialog = await screen.findByRole("dialog", { name: "Edit question stem" });
  const textarea = within(dialog).getByRole("textbox", { name: "Question" });

  fireEvent.change(textarea, { target: { value: "   \n " } });

  expect(within(dialog).getByRole("alert")).toHaveTextContent("Question stem cannot be empty.");
  expect(within(dialog).getByRole("button", { name: "Save changes" })).toBeDisabled();
  expect(state.patches).toHaveLength(0);
});

it("turns an imported page excerpt into a reference figure when the stem is rewritten", async () => {
  const excerpt = `${PREFIX}/practice/pdf-imports/${"a".repeat(32)}/excerpt/1/40/160`;
  const state = mockBank([
    entry(9, `Incomplete OCR text\n\n![Original PDF question](${excerpt})`),
  ]);
  render(<QuestionBankSection embedded />);

  fireEvent.click(await screen.findByRole("button", { name: "Edit question stem" }));
  const dialog = await screen.findByRole("dialog", { name: "Edit question stem" });
  const textarea = within(dialog).getByRole("textbox", { name: "Question" }) as HTMLTextAreaElement;
  fireEvent.change(textarea, {
    target: { value: `Complete corrected text\n\n![Original PDF question](${excerpt})` },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Save changes" }));

  await waitFor(() => expect(state.patches).toHaveLength(1));
  // The scan stays attached, but as a reference, so the corrected text is
  // shown instead of the image-only view used for an unedited transcription.
  expect(state.patches[0].body.question).toBe(
    `Complete corrected text\n\n![PDF question](${excerpt})`,
  );
});

it("edits question type, options, answer key, explanation, difficulty and mistake tags together", async () => {
  const state = mockBank([entry(11, "Rewrite me as a multiple-select question?")]);
  render(<QuestionBankSection embedded />);

  fireEvent.click(await screen.findByRole("button", { name: "Edit question stem" }));
  const dialog = await screen.findByRole("dialog", { name: "Edit question stem" });

  fireEvent.change(within(dialog).getByRole("combobox", { name: "Question type" }), {
    target: { value: "multi_choice" },
  });
  fireEvent.change(within(dialog).getByRole("textbox", { name: "Option A" }), {
    target: { value: "one" },
  });
  fireEvent.change(within(dialog).getByRole("textbox", { name: "Option B" }), {
    target: { value: "two" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Add option" }));
  fireEvent.change(within(dialog).getByRole("textbox", { name: "Option C" }), {
    target: { value: "three" },
  });

  fireEvent.change(within(dialog).getByRole("textbox", { name: "Reference Answer" }), {
    target: { value: "A,C" },
  });
  fireEvent.change(within(dialog).getByRole("textbox", { name: "Explanation" }), {
    target: { value: "A and C are the non-zero roots." },
  });
  fireEvent.change(within(dialog).getByRole("combobox", { name: "Difficulty" }), {
    target: { value: "medium" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Incomplete Cases" }));
  fireEvent.change(within(dialog).getByRole("textbox", { name: "Mistake diagnosis" }), {
    target: { value: "Forgot the negative root." },
  });

  const save = within(dialog).getByRole("button", { name: "Save changes" });
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save);

  await waitFor(() => expect(state.patches).toHaveLength(1));
  expect(state.patches[0].path).toBe(`${PREFIX}/entries/11`);
  expect(state.patches[0].body).toEqual({
    question_type: "multi_choice",
    options: { A: "one", B: "two", C: "three" },
    correct_answer: "A,C",
    explanation: "A and C are the non-zero roots.",
    difficulty: "medium",
    error_causes: ["incomplete_cases"],
    ai_judgment: "Forgot the negative root.",
  });
  // The learner did not opt in, so the saved attempt is not re-graded.
  expect(state.patches[0].body).not.toHaveProperty("regrade_current");
});

it("refuses to save choice questions with fewer than two options", async () => {
  const state = mockBank([entry(12, "Choose one")]);
  render(<QuestionBankSection embedded />);

  fireEvent.click(await screen.findByRole("button", { name: "Edit question stem" }));
  const dialog = await screen.findByRole("dialog", { name: "Edit question stem" });
  fireEvent.change(within(dialog).getByRole("combobox", { name: "Question type" }), {
    target: { value: "single_choice" },
  });
  fireEvent.change(within(dialog).getByRole("textbox", { name: "Option B" }), {
    target: { value: "   " },
  });

  expect(within(dialog).getByRole("alert")).toHaveTextContent(
    "Choice questions need at least two non-empty options.",
  );
  expect(within(dialog).getByRole("button", { name: "Save changes" })).toBeDisabled();
  expect(state.patches).toHaveLength(0);
});

it("edits one part while retaining the shared stem and the other part", async () => {
  const parts: NonNullable<NotebookEntry["parts"]> = [
    { question: "First prompt", question_type: "fill_blank", points: 2, correct_answer: "4",
      options: {}, explanation: "", knowledge_points: ["Sum"], textbook_section_id: "" },
    { question: "Second prompt", question_type: "single_choice", points: 3, correct_answer: "A",
      options: { A: "Yes", B: "No" }, explanation: "Reason", knowledge_points: [], textbook_section_id: "" },
  ];
  const state = mockBank([entry(91, "Combined question", {
    question_type: "multipart", shared_stem: "Just the stem", user_answer: '["4","B"]', parts,
  })]);
  render(<QuestionBankSection embedded />);
  fireEvent.click(await screen.findByRole("button", { name: "Edit question stem" }));
  const editor = within(await screen.findByRole("dialog", { name: "Edit question stem" }));
  expect(editor.getByDisplayValue("Just the stem")).toBeVisible();
  const second = within(editor.getByRole("group", { name: "Part 2" }));
  fireEvent.change(second.getByRole("textbox", { name: "Reference Answer" }), { target: { value: "B" } });
  fireEvent.change(second.getByRole("spinbutton", { name: "Points" }), { target: { value: "6" } });
  fireEvent.click(editor.getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(state.patches).toHaveLength(1));
  expect(state.patches[0].body).toEqual({ parts: [parts[0], { ...parts[1], correct_answer: "B", points: 6 }] });
});
