import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import QuestionBankSection from "@/components/space/question-bank/QuestionBankSection";
import { initI18n } from "@/i18n/init";
import type { NotebookEntry, QuestionVariant } from "@/lib/notebook-api";

beforeEach(() => {
  window.history.replaceState(null, "", "/space/questions");
});

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
initI18n("en");

const PREFIX = "/api/question-notebook";

function entry(id: number, stem: string): NotebookEntry {
  return {
    id,
    session_id: "",
    session_title: "",
    turn_id: "",
    question_id: String(id),
    question: stem,
    question_type: "short_answer",
    options: {},
    correct_answer: "A reference answer",
    explanation: "",
    user_answer: "",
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
  };
}

const SUMMARY = "二次函数最值题，考查配方法；本次变式覆盖基础计算与逆向辨析。";
const ANALYSIS = "**考点定位**：二次函数最值。**题眼**：对称轴。**易错预警**：漏看定义域。";
const METHOD_TABLE =
  "| 出题形态 | 破题口诀 |\n| --- | --- |\n| 求最值 | 一看开口，二看轴 |";

const VARIANTS: QuestionVariant[] = [
  {
    question: "Variant one?",
    question_type: "short_answer",
    options: {},
    correct_answer: "-3",
    explanation: "Complete the square.",
    difficulty: "easy",
    focus: "completing the square",
    type_summary: "二次函数最值·基础计算。",
    variation: "同时求取最值时的取值",
  },
  {
    question: "Variant two?",
    question_type: "single_choice",
    options: { A: "one", B: "two" },
    correct_answer: "B",
    explanation: "Inspect the options.",
    difficulty: "medium",
    focus: "reading the options",
    type_summary: "二次函数最值·逆向辨析。",
    variation: "从求最值改为辨认最值",
  },
];

function mockBank({
  variants = VARIANTS,
  generateStatus = 200,
  cached = false,
  entries = [entry(7, "Source question?")],
}: {
  variants?: QuestionVariant[];
  generateStatus?: number;
  cached?: boolean;
  entries?: NotebookEntry[];
} = {}) {
  const state = {
    entries,
    generated: 0,
    saves: [] as Record<string, unknown>[],
    refreshes: 0,
    generateBody: null as unknown,
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = new URL(String(input), "http://localhost").pathname;
    const method = init?.method ?? "GET";
    if (method === "POST" && path.endsWith("/variants/save")) {
      const body = JSON.parse(String(init?.body)) as { variants: QuestionVariant[] };
      state.saves.push(body);
      return Response.json({
        ids: body.variants.map((_, index) => 100 + index),
        created: body.variants.length,
        existing: 0,
      });
    }
    if (method === "GET" && path.endsWith("/variants")) {
      if (!cached) {
        return Response.json({ summary: "", analysis: "", method_table: "", variants: [], cached: false });
      }
      return Response.json({
        summary: SUMMARY,
        analysis: ANALYSIS,
        method_table: METHOD_TABLE,
        variants,
        cached: true,
      });
    }
    if (method === "POST" && path.endsWith("/variants")) {
      state.generated += 1;
      state.generateBody = JSON.parse(String(init?.body));
      if (generateStatus !== 200) {
        return Response.json({ detail: "variants_invalid" }, { status: generateStatus });
      }
      return Response.json({
        summary: SUMMARY,
        analysis: ANALYSIS,
        method_table: METHOD_TABLE,
        variants,
      });
    }
    if (path.endsWith("/entries")) {
      state.refreshes += 1;
      const query = new URL(String(input), "http://localhost").searchParams;
      const visible = state.entries.filter(item =>
        (!query.has("difficulty") || item.difficulty === query.get("difficulty")) &&
        (!query.has("mistakes_only") || item.result === "incorrect") &&
        (!query.has("family_root_id") ||
          item.id === Number(query.get("family_root_id")) || item.parent_entry_id === Number(query.get("family_root_id")))
      );
      return Response.json({ items: visible, total: visible.length });
    }
    if (path.endsWith("/curriculum")) {
      return Response.json({ edition: "", volumes: [] });
    }
    if (path.endsWith("/stats")) {
      return Response.json({
        total: 1,
        wrong: 1,
        unresolved: 1,
        bookmarked: 0,
        uncategorized: 1,
      });
    }
    if (path.endsWith("/categories") || path.endsWith("/materials")) {
      return Response.json([]);
    }
    return Response.json({});
  });
  return state;
}

it("keeps the resolution button locked while the parent needs a variant", async () => {
  mockBank({
    entries: [{
      ...entry(7, "Source question?"),
      result: "correct",
      is_correct: true,
      practice: {
        is_mistake: true,
        requires_transfer: true,
        due_at: 200,
        review_count: 4,
        last_answer: "A",
        last_rating: "good",
      },
    }],
  });
  render(<QuestionBankSection embedded />);
  expect(await screen.findByRole("button", { name: "Variant check required" })).toBeDisabled();
  expect(screen.getByText("Variant check required", { selector: "span:not([role=tooltip])" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Mark Resolved" })).toBeNull();
});

it("generates same-skill variants and files only the reviewed picks", async () => {
  const state = mockBank();
  render(<QuestionBankSection embedded />);

  fireEvent.click(await screen.findByRole("button", { name: "Generate similar questions" }));
  const dialog = await screen.findByRole("dialog", { name: "Generate similar questions" });
  expect(await within(dialog).findByText("Source question?")).toBeInTheDocument();

  fireEvent.click(within(dialog).getByRole("button", { name: "Generate" }));

  expect(await within(dialog).findByText("Variant one?")).toBeInTheDocument();
  expect(within(dialog).getByText("Variant two?")).toBeInTheDocument();
  // The set summary and each variant's type summary tell the learner what
  // kind of question they are looking at.
  expect(within(dialog).getByText(SUMMARY)).toBeInTheDocument();
  // The dialog also shows the teacher's 母题拆解 and 通法表 above/below the set.
  expect(within(dialog).getByText(/考点定位/)).toBeInTheDocument();
  expect(within(dialog).getByText("破题口诀")).toBeInTheDocument();
  expect(within(dialog).getByText("二次函数最值·基础计算。")).toBeInTheDocument();
  expect(within(dialog).getByText(/同时求取最值时的取值/)).toBeInTheDocument();
  expect(state.generated).toBe(1);
  expect(state.generateBody).toEqual({ count: 3, language: "en" });

  fireEvent.click(within(dialog).getByRole("checkbox", { name: "Select 2" }));
  fireEvent.click(within(dialog).getByRole("button", { name: "Add to question bank" }));

  await waitFor(() => expect(state.saves).toHaveLength(1));
  expect(state.saves[0].variants).toHaveLength(1);
  expect((state.saves[0].variants as QuestionVariant[])[0].question).toBe("Variant one?");
  await waitFor(() =>
    expect(screen.queryByRole("dialog", { name: "Generate similar questions" })).not.toBeInTheDocument(),
  );
  // Filing variants re-reads the bank so the new rows appear in place.
  expect(state.refreshes).toBeGreaterThan(1);
});

it("disables saving when every variant is deselected", async () => {
  const state = mockBank();
  render(<QuestionBankSection embedded />);
  fireEvent.click(await screen.findByRole("button", { name: "Generate similar questions" }));
  const dialog = await screen.findByRole("dialog", { name: "Generate similar questions" });
  fireEvent.click(within(dialog).getByRole("button", { name: "Generate" }));
  await within(dialog).findByText("Variant one?");
  fireEvent.click(within(dialog).getByRole("checkbox", { name: "Select 1" }));
  fireEvent.click(within(dialog).getByRole("checkbox", { name: "Select 2" }));

  expect(within(dialog).getByRole("button", { name: "Add to question bank" })).toBeDisabled();
  expect(state.saves).toHaveLength(0);
});

it("explains an unusable model answer instead of closing the dialog", async () => {
  mockBank({ generateStatus: 502 });
  render(<QuestionBankSection embedded />);
  fireEvent.click(await screen.findByRole("button", { name: "Generate similar questions" }));
  const dialog = await screen.findByRole("dialog", { name: "Generate similar questions" });

  fireEvent.click(within(dialog).getByRole("button", { name: "Generate" }));

  expect(await within(dialog).findByRole("alert")).toHaveTextContent(
    "The model did not return usable variants. Try again.",
  );
  expect(within(dialog).getByRole("button", { name: "Generate" })).toBeEnabled();
});

it("loads persisted positioning, SOP table and variants immediately without regenerating", async () => {
  const state = mockBank({ cached: true });
  render(<QuestionBankSection embedded />);

  fireEvent.click(await screen.findByRole("button", { name: "Generate similar questions" }));
  const dialog = await screen.findByRole("dialog", { name: "Generate similar questions" });

  expect(await within(dialog).findByText("Variant one?")).toBeInTheDocument();
  expect(within(dialog).getByText(/考点定位/)).toBeInTheDocument();
  expect(within(dialog).getByText("破题口诀")).toBeInTheDocument();
  expect(state.generated).toBe(0);
});

it("lets the learner choose a custom variant count before generating", async () => {
  const state = mockBank();
  render(<QuestionBankSection embedded />);
  fireEvent.click(await screen.findByRole("button", { name: "Generate similar questions" }));
  const dialog = await screen.findByRole("dialog", { name: "Generate similar questions" });

  const countGroup = within(dialog).getByRole("group", { name: "Count" });
  fireEvent.click(within(countGroup).getByRole("button", { name: "2" }));
  fireEvent.click(within(dialog).getByRole("button", { name: "Generate" }));

  await within(dialog).findByText("Variant one?");
  expect(state.generateBody).toEqual({ count: 2, language: "en" });
});

it("prints the questions and the solutions as separate sheets", async () => {
  const printed = vi.spyOn(window, "print").mockImplementation(() => {});
  mockBank();
  render(<QuestionBankSection embedded />);
  fireEvent.click(await screen.findByRole("button", { name: "Generate similar questions" }));
  const editor = await screen.findByRole("dialog", { name: "Generate similar questions" });
  fireEvent.click(within(editor).getByRole("button", { name: "Generate" }));
  await within(editor).findByText("Variant one?");

  fireEvent.click(within(editor).getByRole("button", { name: "Print questions" }));
  const worksheet = await screen.findByRole("dialog", { name: "Print selected questions" });
  expect(within(worksheet).getByText("Variant one?")).toBeInTheDocument();
  expect(within(worksheet).queryByText("Complete the square.")).not.toBeInTheDocument();
  // Separate sheets do not offer the combined "questions + answers" mode.
  expect(
    within(worksheet).queryByRole("checkbox", { name: "Include answers and explanations" }),
  ).not.toBeInTheDocument();
  const printQuestions = within(worksheet).getByRole("button", { name: "Print / PDF" });
  await waitFor(() => expect(printQuestions).toBeEnabled());
  fireEvent.click(printQuestions);
  expect(printed).toHaveBeenCalledTimes(1);

  fireEvent.click(within(worksheet).getByRole("button", { name: "Close" }));
  const editorAgain = await screen.findByRole("dialog", { name: "Generate similar questions" });
  fireEvent.click(within(editorAgain).getByRole("button", { name: "Print solutions" }));
  const solutions = await screen.findByRole("dialog", { name: "Print solutions" });
  expect(within(solutions).getByText("Complete the square.")).toBeInTheDocument();
  expect(within(solutions).getByText(/考点定位/)).toBeInTheDocument();
  expect(within(solutions).getByText("破题口诀")).toBeInTheDocument();
  expect(within(solutions).getByText("二次函数最值·基础计算。")).toBeInTheDocument();
  expect(within(solutions).queryByText("Variant one?")).not.toBeInTheDocument();
  const printSolutions = within(solutions).getByRole("button", { name: "Print / PDF" });
  await waitFor(() => expect(printSolutions).toBeEnabled());
  fireEvent.click(printSolutions);
  expect(printed).toHaveBeenCalledTimes(2);

  fireEvent.click(within(solutions).getByRole("button", { name: "Close" }));
  const editorThird = await screen.findByRole("dialog", { name: "Generate similar questions" });
  fireEvent.click(within(editorThird).getByRole("button", { name: "Print summary & SOP" }));
  const summarySheet = await screen.findByRole("dialog", { name: "Print summary & SOP" });
  expect(within(summarySheet).getByText("Source question?")).toBeInTheDocument();
  expect(within(summarySheet).getByText(SUMMARY)).toBeInTheDocument();
  expect(within(summarySheet).getByText("破题口诀")).toBeInTheDocument();
  const printSummary = within(summarySheet).getByRole("button", { name: "Print / PDF" });
  await waitFor(() => expect(printSummary).toBeEnabled());
  fireEvent.click(printSummary);
  expect(printed).toHaveBeenCalledTimes(3);
});

it("saves the picked variants and starts practising them immediately", async () => {
  const state = mockBank();
  const practiced: number[][] = [];
  render(<QuestionBankSection embedded onPractice={ids => practiced.push(ids)} />);

  fireEvent.click(await screen.findByRole("button", { name: "Generate similar questions" }));
  const dialog = await screen.findByRole("dialog", { name: "Generate similar questions" });
  fireEvent.click(within(dialog).getByRole("button", { name: "Generate" }));
  await within(dialog).findByText("Variant one?");
  // Every generated variant starts selected in this dialog.
  fireEvent.click(within(dialog).getByRole("button", { name: "Save & practice now" }));

  await waitFor(() => expect(practiced).toEqual([[100, 101]]));
  expect(state.saves).toHaveLength(1);
  expect((state.saves[0].variants as QuestionVariant[])[0].question).toBe("Variant one?");
  await waitFor(() =>
    expect(
      screen.queryByRole("dialog", { name: "Generate similar questions" }),
    ).not.toBeInTheDocument(),
  );
});

it("opens the full family from filtered mistakes and restores the previous view", async () => {
  const child = entry(31, "Child variant?");
  child.difficulty = "hard";
  child.parent_entry_id = 7;
  child.lineage_relation = "variant";
  child.variant_tier = "reverse";
  const mother = { ...entry(7, "Source question?"), difficulty: "medium", result: "correct" as const, is_correct: true };
  mockBank({ entries: [mother, child] });
  render(<QuestionBankSection embedded mistakesOnly />);

  fireEvent.change(screen.getByRole("combobox", { name: "Difficulty" }), { target: { value: "hard" } });
  const badge = await screen.findByRole("button", { name: /Variant · Reverse Condition \(#7\)/ });
  expect(screen.queryByText(mother.question)).toBeNull();
  fireEvent.click(badge);

  expect(await screen.findByText(mother.question)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Question family #7" }));
  await waitFor(() => expect(screen.queryByText(mother.question)).toBeNull());
  expect(screen.getByRole("combobox", { name: "Difficulty" })).toHaveValue("hard");
  expect(screen.getByText(child.question)).toBeInTheDocument();
});

it("shows mastered-variant progress in the mother card drawer", async () => {
  const mother = entry(7, "Source question?");
  mother.variant_children = [
    {
      id: 41,
      parent_entry_id: 7,
      lineage_relation: "variant",
      variant_tier: "basic",
      question_preview: "Basic child?",
      question_type: "short_answer",
      difficulty: "easy",
      result: "correct",
      is_correct: true,
      resolved: true,
      review_count: 2,
      due_at: null,
      mastered: true,
    },
    {
      id: 42,
      parent_entry_id: 7,
      lineage_relation: "variant",
      variant_tier: "reverse",
      question_preview: "Reverse child?",
      question_type: "short_answer",
      difficulty: "medium",
      result: "incorrect",
      is_correct: false,
      resolved: false,
      review_count: 1,
      due_at: 100,
      mastered: false,
    },
  ];
  mockBank({ entries: [mother] });
  render(<QuestionBankSection embedded />);

  const summary = await screen.findByText("Linked variants (1/2 mastered)");
  expect(summary).toBeInTheDocument();
  fireEvent.click(summary);
  expect(await screen.findByText("Basic child?")).toBeInTheDocument();
  expect(screen.getByText("Reverse child?")).toBeInTheDocument();
  expect(screen.getByText("Pending practice")).toBeInTheDocument();
});
