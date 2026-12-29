import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import QuestionBankSection from "@/components/space/question-bank/QuestionBankSection";
import { PracticeSession } from "@/components/learning/practice/PracticeSession";
import { initI18n } from "@/i18n/init";
import type { NotebookEntry } from "@/lib/notebook-api";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
initI18n("en");

function makeEntry(id: number, overrides: Partial<NotebookEntry> = {}): NotebookEntry {
  return {
    id,
    session_id: "",
    session_title: "",
    turn_id: "",
    question_id: String(id),
    question: "Solve $2x = 6$",
    question_type: "single_choice",
    options: { A: "2", B: "3" },
    correct_answer: "A",
    explanation: "Old explanation",
    user_answer: "B",
    difficulty: "easy",
    source: "import",
    material_id: "",
    material_title: "Algebra Worksheet",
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

it("sends full-field delta PATCH with optional regrade_current and renders lineage drawer", async () => {
  const patches: Record<string, unknown>[] = [];
  const practicedIds: number[][] = [];
  const entries: NotebookEntry[] = [
    makeEntry(10, {
      variant_children: [
        {
          id: 21,
          parent_entry_id: 10,
          lineage_relation: "variant",
          variant_tier: "reverse",
          question_preview: "If x = 3 satisfies ax = 6, find a.",
          question_type: "fill_blank",
          difficulty: "medium",
          result: "ungraded",
          is_correct: false,
          resolved: false,
          review_count: 0,
          due_at: null,
          mastered: false,
        },
      ],
    }),
  ];

  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = new URL(String(input), "http://localhost").pathname;
    const method = init?.method ?? "GET";
    if (path.endsWith("/entries") && method === "GET") {
      return Response.json({ items: entries, total: entries.length });
    }
    if (path.endsWith("/curriculum")) return Response.json({ edition: "", volumes: [] });
    if (path.endsWith("/stats")) {
      return Response.json({ total: 1, wrong: 1, unresolved: 1, bookmarked: 0, uncategorized: 1 });
    }
    if (path.endsWith("/categories") || path.endsWith("/materials")) return Response.json([]);
    if (method === "PATCH" && path.endsWith("/entries/10")) {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      patches.push(body);
      return Response.json({ updated: true, id: 10 });
    }
    return Response.json({});
  });

  render(<QuestionBankSection embedded onPractice={ids => practicedIds.push(ids)} />);

  // Mother card shows linked variants drawer and "Practice variants" triggers onPractice([21])
  expect(await screen.findByText(/Linked variants \(0\/1 mastered\)/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Practice variants" }));
  expect(practicedIds).toEqual([[21]]);

  // Open editor and update Reference Answer + check Re-grade checkbox
  fireEvent.click(screen.getByRole("button", { name: "Edit question stem" }));
  const dialog = await screen.findByRole("dialog", { name: "Edit question stem" });
  const answerInput = within(dialog).getByRole("textbox", { name: "Reference Answer" });
  fireEvent.change(answerInput, { target: { value: "B" } });

  const regradeCheckbox = within(dialog).getByRole("checkbox", {
    name: /Re-grade my saved answer/,
  });
  fireEvent.click(regradeCheckbox);
  fireEvent.click(within(dialog).getByRole("button", { name: "Save changes" }));

  await waitFor(() => expect(patches).toHaveLength(1));
  expect(patches[0]).toEqual({
    correct_answer: "B",
    regrade_current: true,
  });
});

it("supports progressive Socratic hints, hard rating cap, and transfer variant prompt in PracticeSession", async () => {
  const reviews: Record<string, unknown>[] = [];
  const motherEntry = makeEntry(50, {
    question: "Which roots satisfy $x^2 = 1$?",
    question_type: "multi_choice",
    options: { A: "1", B: "0", C: "-1" },
    correct_answer: "A,C",
  });
  const variantEntry = makeEntry(51, {
    question: "If $x^2 = a$ has root $2$, find $a$.",
    question_type: "fill_blank",
    options: {},
    correct_answer: "4",
    parent_entry_id: 50,
    lineage_relation: "variant",
    variant_tier: "reverse",
  });

  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = new URL(String(input), "http://localhost").pathname;
    const method = init?.method ?? "GET";
    if (method === "GET" && path.endsWith("/practice/questions/50")) {
      return Response.json({
        entry: motherEntry,
        state: { version: 0, review_count: 0, is_mistake: true, due_at: 100 },
      });
    }
    if (method === "GET" && path.endsWith("/practice/questions/51")) {
      return Response.json({
        entry: variantEntry,
        state: { version: 0, review_count: 0, is_mistake: false, due_at: null },
      });
    }
    if (method === "POST" && path.endsWith("/practice/questions/50/hints")) {
      return Response.json({
        hint_1: "Consider both positive and negative roots.",
        hint_2: "Factor $x^2 - 1 = (x-1)(x+1) = 0$.",
        language: "en",
        cached: false,
      });
    }
    if (method === "POST" && path.endsWith("/practice/questions/50/check")) {
      return Response.json({ correct: true, verdict: "correct", matched_blanks: 2, total_blanks: 2 });
    }
    if (method === "POST" && path.endsWith("/practice/questions/50/review")) {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      reviews.push(body);
      return Response.json({
        due_at: 500,
        correct: true,
        verdict: "correct",
        rating: body.rating,
        is_mistake: true,
        hints_used: body.hints_used,
        unmastered_variants: [
          {
            id: 51,
            variant_tier: "reverse",
            difficulty: "medium",
            question_preview: "If x^2 = a has root 2, find a.",
          },
        ],
      });
    }
    return Response.json({});
  });

  render(<PracticeSession ids={[50]} onClose={() => undefined} />);

  // Request Level-1 hint
  const hintBtn = await screen.findByRole("button", { name: "Get a hint (0/2)" });
  fireEvent.click(hintBtn);
  expect(await screen.findByText(/Consider both positive and negative roots/)).toBeInTheDocument();

  // Request Level-2 hint
  fireEvent.click(screen.getByRole("button", { name: "Show step-2 hint (1/2)" }));
  expect(await screen.findByText(/Factor/)).toBeInTheDocument();

  // Select A and C, then check answer
  const checkboxes = screen.getAllByRole("checkbox");
  fireEvent.click(checkboxes[0]);
  fireEvent.click(checkboxes[2]);
  fireEvent.click(screen.getByRole("button", { name: "Check and reveal answer" }));

  // Because hints were used, Good/Easy are locked and only Again/Hard are offered
  expect(await screen.findByText(/Solved with hints — choose Again or Hard/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Mastered · Next question" })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /^Hard/ }));
  await waitFor(() => expect(reviews).toHaveLength(1));
  expect(reviews[0].hints_used).toBe(2);
  expect(reviews[0].rating).toBe("hard");

  // Transfer verification prompt appears; adding variant queues question 51
  expect(await screen.findByText("Verify transfer with a linked variant?")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Add variant to this round" }));
  expect(await screen.findByText(/has root/)).toBeInTheDocument();
});

it("gates a partially correct answer to Again or Hard only", async () => {
  const reviews: Record<string, unknown>[] = [];
  const entry = makeEntry(60, {
    question: "Which roots satisfy $x^2 = 1$?",
    question_type: "multi_choice",
    options: { A: "1", B: "0", C: "-1" },
    correct_answer: "A,C",
  });

  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = new URL(String(input), "http://localhost").pathname;
    const method = init?.method ?? "GET";
    if (method === "GET" && path.endsWith("/practice/questions/60")) {
      return Response.json({
        entry,
        state: { version: 0, review_count: 0, is_mistake: true, due_at: 100 },
      });
    }
    if (method === "POST" && path.endsWith("/practice/questions/60/check")) {
      return Response.json({
        correct: false,
        verdict: "partial",
        matched_blanks: 1,
        total_blanks: 2,
      });
    }
    if (method === "POST" && path.endsWith("/practice/questions/60/review")) {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      reviews.push(body);
      return Response.json({
        due_at: 600,
        correct: false,
        verdict: "partial",
        rating: body.rating,
        is_mistake: true,
        hints_used: 0,
        unmastered_variants: [],
      });
    }
    return Response.json({});
  });

  render(<PracticeSession ids={[60]} onClose={() => undefined} />);

  const checkboxes = await screen.findAllByRole("checkbox");
  fireEvent.click(checkboxes[0]);
  fireEvent.click(screen.getByRole("button", { name: "Check and reveal answer" }));

  expect(
    await screen.findByText("Partially correct — choose Again or Hard"),
  ).toBeInTheDocument();
  // A partial answer can never be recorded as mastered or easy.
  expect(
    screen.queryByRole("button", { name: "Mastered · Next question" }),
  ).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Easy" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^Again/ })).toBeEnabled();
  expect(screen.getByRole("button", { name: /^Hard/ })).toBeEnabled();

  fireEvent.click(screen.getByRole("button", { name: /^Hard/ }));
  await waitFor(() => expect(reviews).toHaveLength(1));
  expect(reviews[0]).toMatchObject({ rating: "hard", verdict: "partial", hints_used: 0 });
});
