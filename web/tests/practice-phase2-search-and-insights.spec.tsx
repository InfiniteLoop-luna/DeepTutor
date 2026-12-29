import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { PracticeImport } from "@/components/learning/practice/PracticeImport";
import { PracticeInsights } from "@/components/learning/practice/PracticeInsights";
import PdfQuestionEditor from "@/components/space/question-bank/PdfQuestionEditor";
import QuestionBankSection from "@/components/space/question-bank/QuestionBankSection";
import { initI18n } from "@/i18n/init";
import * as notebookApi from "@/lib/notebook-api";
import * as practiceApi from "@/lib/practice-api";
import type { PdfImportQuestion } from "@/lib/question-bank-pdf-api";

const replace = vi.fn();
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams("stats_days=30"),
  useRouter: () => ({ replace }),
  usePathname: () => "/space/questions",
}));

vi.mock("@/components/video-lesson/QuestionLessonDialog", () => ({
  default: ({ entryId, onClose }: { entryId?: number; onClose: () => void }) => (
    <div role="dialog" aria-label={`Lesson dialog for #${entryId}`}>
      <span>{`Opened lesson #${entryId}`}</span>
      <button type="button" onClick={onClose}>
        Close lesson
      </button>
    </div>
  ),
}));

vi.mock("@/lib/practice-api", async importOriginal => ({
  ...(await importOriginal<typeof practiceApi>()),
  getPracticeAnalytics: vi.fn(),
  previewPracticeImport: vi.fn(),
  commitPracticeImport: vi.fn(),
}));

vi.mock("@/lib/notebook-api", async importOriginal => ({
  ...(await importOriginal<typeof notebookApi>()),
  listNotebookEntries: vi.fn(),
  listCategories: vi.fn(),
  getQuestionBankStats: vi.fn(),
  listQuestionBankMaterials: vi.fn(),
  getTextbookCatalog: vi.fn(),
}));

initI18n("en");

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    }
  );
});

it("lets learners choose merge-mistake vs save-as-variant in spreadsheet and PDF previews", async () => {
  vi.mocked(practiceApi.previewPracticeImport).mockResolvedValue({
    token: "b".repeat(32),
    total: 2,
    valid: 2,
    errors: [],
    samples: [
      {
        question: "Find min of f(x) = \\dfrac{1}{2}x^2 - 2x + 3",
        question_type: "fill_blank",
        correct_answer: "1",
        tags: [],
      },
      {
        question: "Find min of f(x) = \\frac{1}{2}x^2 - 4x + 9",
        question_type: "fill_blank",
        correct_answer: "1",
        tags: [],
      },
    ],
    dedup_matches: [
      {
        index: 0,
        question: "Find min of f(x) = \\dfrac{1}{2}x^2 - 2x + 3",
        question_type: "fill_blank",
        correct_answer: "1",
        tags: [],
        dedup_action: "merge_mistake",
        match: {
          entry_id: 11,
          root_entry_id: 11,
          question_preview: "Find min of f(x) = 1/2 x^2 - 2x + 3",
          match_kind: "exact",
          similarity: 1.0,
          parameters_differ: false,
          suggested_action: "merge_mistake",
        },
      },
      {
        index: 1,
        question: "Find min of f(x) = \\frac{1}{2}x^2 - 4x + 9",
        question_type: "fill_blank",
        correct_answer: "1",
        tags: [],
        dedup_action: "save_as_variant",
        match: {
          entry_id: 11,
          root_entry_id: 11,
          question_preview: "Find min of f(x) = 1/2 x^2 - 2x + 3",
          match_kind: "similar",
          similarity: 0.94,
          parameters_differ: true,
          suggested_action: "save_as_variant",
        },
      },
    ],
  });
  vi.mocked(practiceApi.commitPracticeImport).mockResolvedValue({
    created: 1,
    duplicates: 0,
    variants: 1,
    updated_mistakes: 1,
  });

  const onImported = vi.fn();
  render(<PracticeImport onClose={vi.fn()} onImported={onImported} initialTarget="mistakes" />);
  fireEvent.change(screen.getByLabelText(/Choose a question file/), {
    target: { files: [new File(["[]"], "batch.json", { type: "application/json" })] },
  });

  expect(await screen.findByText("2 matched or similar questions detected")).toBeInTheDocument();
  expect(screen.getByText("Same question found in bank (#11)")).toBeInTheDocument();
  expect(screen.getByText("Similar question found in bank (#11 · 94%)")).toBeInTheDocument();

  const selectors = screen.getAllByLabelText("Duplicate handling") as HTMLSelectElement[];
  expect(selectors[0].value).toBe("merge_mistake");
  expect(selectors[1].value).toBe("save_as_variant");

  // Override row 1 to save_new and verify commit receives the resolution map.
  fireEvent.change(selectors[1], { target: { value: "save_new" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm import" }));

  await waitFor(() =>
    expect(practiceApi.commitPracticeImport).toHaveBeenCalledWith("b".repeat(32), {
      "1": "save_new",
    })
  );
  expect(onImported).toHaveBeenCalledOnce();

  // Also verify PDF draft question editor exposes the same merge vs variant control.
  const onPdfChange = vi.fn();
  const pdfRow: PdfImportQuestion = {
    id: "pdf-q1",
    page: 1,
    end_page: 1,
    number: "1",
    question: "Conic variant stem",
    correct_answer: "1/2",
    question_type: "fill_blank",
    options: {},
    explanation: "",
    difficulty: "medium",
    tags: [],
    textbook_section_id: "",
    approved: true,
    status: "pending",
    entry_id: null,
    dedup_match: {
      entry_id: 25,
      root_entry_id: 25,
      question_preview: "Original conic question",
      match_kind: "similar",
      similarity: 0.91,
      parameters_differ: true,
      suggested_action: "save_as_variant",
    },
  };
  render(
    <PdfQuestionEditor
      question={pdfRow}
      pageCount={1}
      importTarget="mistakes"
      catalog={null}
      disabled={false}
      onChange={onPdfChange}
    />
  );
  const pdfRegion = screen.getByRole("region", { name: "Duplicate handling" });
  const pdfSelect = within(pdfRegion).getByLabelText("Duplicate handling") as HTMLSelectElement;
  expect(pdfSelect.value).toBe("save_as_variant");
  fireEvent.change(pdfSelect, { target: { value: "merge_mistake" } });
  expect(onPdfChange).toHaveBeenCalledWith({
    dedup_action: "merge_mistake",
    dedup_target_id: 25,
  });
});

it("filters the question bank by similar questions and restores the list when dismissed", async () => {
  vi.mocked(notebookApi.listCategories).mockResolvedValue([]);
  vi.mocked(notebookApi.getQuestionBankStats).mockResolvedValue({
    total: 2,
    wrong: 1,
    unresolved: 1,
    bookmarked: 0,
    uncategorized: 2,
  });
  vi.mocked(notebookApi.listQuestionBankMaterials).mockResolvedValue([]);
  vi.mocked(notebookApi.getTextbookCatalog).mockResolvedValue({
    edition: "",
    volumes: [],
    subjects: [],
  });
  const firstEntry = {
    id: 42,
    session_id: "s1",
    session_title: "Calculus",
    turn_id: "t1",
    question_id: "q42",
    question: "Find the derivative zeros of f(x) = x^3 - 3x",
    question_type: "short_answer",
    options: {},
    correct_answer: "x = ±1",
    explanation: "",
    difficulty: "medium",
    user_answer: "",
    source: "chat",
    material_id: "",
    material_title: "",
    section_id: "",
    section_title: "",
    score_trend: "new",
    is_correct: false,
    resolved: false,
    bookmarked: false,
    followup_session_id: "",
    categories: [],
    created_at: 100,
    updated_at: 100,
  } as unknown as notebookApi.NotebookEntry;
  const similarEntry = {
    ...firstEntry,
    id: 77,
    question_id: "q77",
    question: "Find the monotone intervals of g(x) = x^3 - 12x",
  } as unknown as notebookApi.NotebookEntry;

  vi.mocked(notebookApi.listNotebookEntries).mockImplementation(async filter => {
    if (filter?.similar_to === 42) {
      return { items: [similarEntry], total: 1 };
    }
    return { items: [firstEntry, similarEntry], total: 2 };
  });

  render(<QuestionBankSection />);
  expect(await screen.findByText(/Find the derivative zeros/)).toBeInTheDocument();

  const findButtons = screen.getAllByRole("button", { name: "Find similar in bank" });
  await userEvent.click(findButtons[0]);

  expect(await screen.findByRole("button", { name: /Similar to #42/ })).toBeInTheDocument();
  expect(notebookApi.listNotebookEntries).toHaveBeenLastCalledWith(
    expect.objectContaining({ similar_to: 42 })
  );
  expect(await screen.findByText(/Find the monotone intervals/)).toBeInTheDocument();
  expect(screen.queryByText(/Find the derivative zeros/)).not.toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: /Similar to #42/ }));
  expect(await screen.findByText(/Find the derivative zeros/)).toBeInTheDocument();
});

it("renders Learning Analytics 2.0 heatmap, 30-day error-cause trends, and stubborn Top 10 lesson entry", async () => {
  vi.mocked(practiceApi.getPracticeAnalytics).mockResolvedValue({
    timezone: "UTC",
    days: 30,
    start_date: "2026-11-15",
    end_date: "2026-12-14",
    updated_at: 200,
    totals: { questions: 6, mistakes: 3, reviews: 8 },
    average_retention: 0.875,
    retention_count: 4,
    daily: [
      { date: "2026-12-13", questions: 2, mistakes: 1, reviews: 3 },
      { date: "2026-12-14", questions: 4, mistakes: 2, reviews: 5 },
    ],
    sources: [{ source: "chat", questions: 6, mistakes: 3, reviews: 8 }],
    first_attempt_coverage: {
      total_questions: 6,
      covered_questions: 4,
      first_attempt_correct: 3,
      first_attempt_accuracy: 0.75,
      unattempted_questions: 1,
      legacy_overwritten_questions: 1,
    },
    unassigned_section_questions: 1,
    curriculum_mastery: [
      {
        id: "math",
        title: "高中数学",
        total: 5,
        covered: 4,
        first_correct: 3,
        first_attempt_accuracy: 0.75,
        mistakes: 2,
        unresolved: 1,
        due: 1,
        chapters: [
          {
            id: "x2-5",
            number: "5",
            title: "一元函数的导数及其应用",
            volume_title: "选择性必修第二册",
            total: 5,
            covered: 4,
            first_correct: 3,
            first_attempt_accuracy: 0.75,
            mistakes: 2,
            unresolved: 1,
            due: 1,
            sections: [
              {
                id: "x2-5.3",
                number: "5.3",
                title: "导数在研究函数中的应用",
                average_retention: 0.91,
                total: 5,
                covered: 4,
                first_correct: 3,
                first_attempt_accuracy: 0.75,
                mistakes: 2,
                unresolved: 1,
                due: 1,
              },
            ],
          },
        ],
      },
    ],
    error_cause_trend: {
      window_days: 30,
      start_date: "2026-11-15",
      end_date: "2026-12-14",
      total_events: 4,
      unannotated_events: 1,
      causes: [
        {
          cause: "incomplete_cases",
          count_30d: 3,
          previous_30d: 1,
          all_time_questions: 2,
          share_30d: 0.75,
        },
        {
          cause: "calculation_slip",
          count_30d: 1,
          previous_30d: 2,
          all_time_questions: 1,
          share_30d: 0.25,
        },
      ],
      daily: [
        {
          date: "2026-12-13",
          total: 1,
          counts: {
            careless_reading: 0,
            concept_confusion: 0,
            strategy_stuck: 0,
            formula_misuse: 0,
            calculation_slip: 1,
            incomplete_cases: 0,
          },
        },
        {
          date: "2026-12-14",
          total: 3,
          counts: {
            careless_reading: 0,
            concept_confusion: 0,
            strategy_stuck: 0,
            formula_misuse: 0,
            calculation_slip: 0,
            incomplete_cases: 3,
          },
        },
      ],
    },
    stubborn_questions: [
      {
        entry_id: 99,
        question_preview: "Classify parameter a when f'(x) = x^2 - ax",
        question_type: "short_answer",
        difficulty: "hard",
        textbook_section_id: "x2-5.3",
        textbook_section_title: "数学 · 5.3 导数在研究函数中的应用",
        lapses: 4,
        review_count: 6,
        resolved: false,
        due_at: 100,
        error_causes: ["incomplete_cases"],
        has_variant_plan: true,
      },
    ],
  });

  render(<PracticeInsights revision={0} />);

  const heatmap = await screen.findByRole("region", { name: "Curriculum mastery heatmap" });
  expect(heatmap).toHaveTextContent("First-attempt accuracy: 75%");
  expect(heatmap).toHaveTextContent(
    "First-attempt accuracy covers 4 of 6 questions (1 unattempted, 1 multi-attempt legacy records excluded)."
  );
  expect(heatmap).toHaveTextContent("Estimated retention · 88% across 4 reviewed questions");
  expect(heatmap).toHaveTextContent("Retention 91%");

  const trends = screen.getByRole("region", { name: "30-day error-cause trends" });
  expect(trends).toHaveTextContent("Incomplete Cases");
  expect(trends).toHaveTextContent("+2");
  await userEvent.click(within(trends).getByRole("button", { name: /Incomplete Cases/ }));
  expect(trends).toHaveTextContent("Total: 3");

  const stubborn = screen.getByRole("region", { name: "Stubborn mistakes Top 10" });
  expect(stubborn).toHaveTextContent("Forgotten 4 times");
  expect(stubborn).toHaveTextContent("Classify parameter a when f'(x) = x^2 - ax");

  await userEvent.click(
    within(stubborn).getByRole("button", { name: "AI illustrated solution" })
  );
  expect(
    await screen.findByRole("dialog", { name: "Lesson dialog for #99" })
  ).toBeInTheDocument();
});
