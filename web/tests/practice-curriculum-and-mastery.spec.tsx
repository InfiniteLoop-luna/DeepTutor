import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { PracticeInsights } from "@/components/learning/practice/PracticeInsights";
import QuestionBankSection from "@/components/space/question-bank/QuestionBankSection";
import { initI18n } from "@/i18n/init";
import * as notebookApi from "@/lib/notebook-api";
import { consumePendingPrompt } from "@/lib/pending-prompt";
import * as practiceApi from "@/lib/practice-api";

const push = vi.fn();
const replace = vi.fn();
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams("stats_days=30"),
  useRouter: () => ({ push, replace }),
  usePathname: () => "/space/questions",
}));

vi.mock("@/lib/practice-api", async importOriginal => ({
  ...(await importOriginal<typeof practiceApi>()),
  getPracticeAnalytics: vi.fn(),
  launchPracticeMasteryHandoff: vi.fn(),
}));

vi.mock("@/lib/notebook-api", async importOriginal => ({
  ...(await importOriginal<typeof notebookApi>()),
  listNotebookEntries: vi.fn(),
  listCategories: vi.fn(),
  getQuestionBankStats: vi.fn(),
  listQuestionBankMaterials: vi.fn(),
  getTextbookCatalog: vi.fn(),
  saveCustomCurriculum: vi.fn(),
  uploadCustomCurriculum: vi.fn(),
  generateCurriculumFromKb: vi.fn(),
  deleteCustomCurriculum: vi.fn(),
  listCurriculumKnowledgeBases: vi.fn(),
}));

initI18n("en");

beforeEach(() => {
  vi.clearAllMocks();
  consumePendingPrompt("mastery_path");
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
});

it("manages custom curriculum trees and launches Mastery Path from a selected chapter", async () => {
  const user = userEvent.setup();
  const customSubject: notebookApi.TextbookSubject = {
    id: "linear-algebra",
    title: "Linear Algebra",
    edition: "7th Edition",
    kb_ref: "user:kb:la_notes",
    custom: true,
    source_kind: "declarative",
    spec_text: "1 Eigenvalues\n1.1 Characteristic Polynomial",
    version: 1,
    volumes: [
      {
        id: "linear-algebra-v1",
        title: "7th Edition",
        chapters: [
          {
            id: "linear-algebra-v1-1",
            number: "1",
            title: "Eigenvalues",
            sections: [
              {
                id: "linear-algebra-v1-1.1",
                number: "1.1",
                title: "Characteristic Polynomial",
              },
            ],
          },
        ],
      },
    ],
  };

  vi.mocked(notebookApi.getTextbookCatalog)
    .mockResolvedValueOnce({
      edition: "PEP A",
      volumes: [],
      subjects: [
        {
          id: "math",
          title: "Mathematics",
          edition: "PEP A",
          kb_ref: "",
          volumes: [],
        },
      ],
    })
    .mockResolvedValue({
      edition: "PEP A",
      volumes: [],
      subjects: [
        {
          id: "math",
          title: "Mathematics",
          edition: "PEP A",
          kb_ref: "",
          volumes: [],
        },
        customSubject,
      ],
    });
  vi.mocked(notebookApi.listCurriculumKnowledgeBases).mockResolvedValue([
    { id: "user:kb:la_notes", name: "la_notes" },
  ]);
  vi.mocked(notebookApi.saveCustomCurriculum).mockResolvedValue(customSubject);
  vi.mocked(notebookApi.listCategories).mockResolvedValue([]);
  vi.mocked(notebookApi.getQuestionBankStats).mockResolvedValue({
    total: 1,
    wrong: 1,
    unresolved: 1,
    bookmarked: 0,
    uncategorized: 1,
  });
  vi.mocked(notebookApi.listQuestionBankMaterials).mockResolvedValue([]);
  vi.mocked(notebookApi.listNotebookEntries).mockResolvedValue({
    total: 1,
    items: [
      {
        id: 42,
        session_id: "s1",
        session_title: "Linear Algebra",
        turn_id: "t1",
        question_id: "q42",
        question: "Find eigenvalues of A",
        question_type: "short_answer",
        options: {},
        correct_answer: "2, 3",
        explanation: "",
        difficulty: "medium",
        user_answer: "1, 4",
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
        textbook_section_id: "linear-algebra-v1-1.1",
        mastery_path_id: "topic_la_1",
        knowledge_point_id: "topic_la_1_m0_kp0",
        practice: {
          is_mistake: true,
          due_at: 1_765_500_000,
          interval_days: 8,
          due_reason: "mastery_pass",
          review_count: 2,
          last_answer: "2, 3",
          last_rating: "good",
        },
        created_at: 1_765_000_000,
        updated_at: 1_765_000_000,
      },
    ],
  });
  vi.mocked(practiceApi.launchPracticeMasteryHandoff).mockResolvedValue({
    path_id: "topic_la_1",
    name: "1 Eigenvalues",
    created: true,
    curriculum_subject_id: "linear-algebra",
    curriculum_node_id: "linear-algebra",
    curriculum_title: "Linear Algebra",
    carried_mistake_ids: [42],
    linked_entry_ids: [42],
    knowledge_points: [
      {
        id: "topic_la_1_m0_kp0",
        name: "1.1 Characteristic Polynomial",
        curriculum_section_id: "linear-algebra-v1-1.1",
        status: "learning",
      },
    ],
    complete: false,
    opening_message: "Diagnose my eigenvalue mistake #42",
  });

  render(<QuestionBankSection mistakesOnly />);

  await waitFor(() => expect(screen.getByText("Manage curriculum")).toBeInTheDocument());
  expect(screen.getByText("Mastery interval boost")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Manage curriculum" }));
  await user.type(screen.getByLabelText("Course title"), "Linear Algebra");
  await user.click(screen.getByRole("button", { name: "Save curriculum" }));

  await waitFor(() =>
    expect(notebookApi.saveCustomCurriculum).toHaveBeenCalledWith(
      expect.objectContaining({ title: "Linear Algebra" }),
    ),
  );
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Study mistakes in Mastery Path" })).toBeInTheDocument(),
  );

  await user.click(screen.getByRole("button", { name: "Study mistakes in Mastery Path" }));
  await waitFor(() =>
    expect(practiceApi.launchPracticeMasteryHandoff).toHaveBeenCalledWith({
      node_id: "linear-algebra",
      entry_ids: undefined,
    }),
  );
  expect(consumePendingPrompt("mastery_path")).toBe("Diagnose my eigenvalue mistake #42");
  expect(push).toHaveBeenCalledWith(expect.stringContaining("/learning/mastery/topic_la_1/sessions"));
});

it("launches Mastery Path with mistakes from weak heatmap chapters and shows mastered badges", async () => {
  const user = userEvent.setup();
  vi.mocked(practiceApi.getPracticeAnalytics).mockResolvedValue({
    timezone: "UTC",
    days: 30,
    start_date: "2026-11-15",
    end_date: "2026-12-14",
    updated_at: 1_765_000_000,
    daily: [{ date: "2026-12-14", questions: 3, mistakes: 2, reviews: 1 }],
    sources: [{ source: "import", questions: 3, mistakes: 2, reviews: 1 }],
    totals: { questions: 3, mistakes: 2, reviews: 1 },
    first_attempt_coverage: {
      total_questions: 3,
      covered_questions: 3,
      first_attempt_correct: 1,
      first_attempt_accuracy: 1 / 3,
      unattempted_questions: 0,
      legacy_overwritten_questions: 0,
    },
    curriculum_mastery: [
      {
        id: "calc",
        title: "Calculus",
        total: 3,
        covered: 3,
        first_correct: 1,
        first_attempt_accuracy: 1 / 3,
        mistakes: 2,
        unresolved: 2,
        due: 2,
        chapters: [
          {
            id: "calc-v1-1",
            number: "1",
            title: "Derivatives",
            volume_title: "Vol 1",
            total: 2,
            covered: 2,
            first_correct: 0,
            first_attempt_accuracy: 0,
            mistakes: 2,
            unresolved: 2,
            due: 2,
            sections: [],
          },
          {
            id: "calc-v1-2",
            number: "2",
            title: "Integrals",
            volume_title: "Vol 1",
            total: 1,
            covered: 1,
            first_correct: 1,
            first_attempt_accuracy: 1,
            mistakes: 0,
            unresolved: 0,
            due: 0,
            mastery_topic: {
              path_id: "topic_int",
              name: "2 Integrals",
              mastered: 2,
              total: 2,
              complete: true,
            },
            sections: [],
          },
        ],
      },
    ],
    stubborn_questions: [],
  });
  vi.mocked(practiceApi.launchPracticeMasteryHandoff).mockResolvedValue({
    path_id: "topic_deriv",
    name: "1 Derivatives",
    created: true,
    curriculum_subject_id: "calc",
    curriculum_node_id: "calc-v1-1",
    curriculum_title: "Calculus · 1 Derivatives",
    carried_mistake_ids: [10, 11],
    linked_entry_ids: [10, 11],
    knowledge_points: [],
    complete: false,
    opening_message: "Help me master Derivatives mistakes",
  });

  render(<PracticeInsights revision={0} />);

  await waitFor(() => expect(screen.getByText("Topic mastered")).toBeInTheDocument());
  const studyBtn = screen.getByRole("button", { name: "Study mistakes in Mastery Path" });
  await user.click(studyBtn);

  await waitFor(() =>
    expect(practiceApi.launchPracticeMasteryHandoff).toHaveBeenCalledWith({
      node_id: "calc-v1-1",
    }),
  );
  expect(consumePendingPrompt("mastery_path")).toBe("Help me master Derivatives mistakes");
  expect(push).toHaveBeenCalledWith(expect.stringContaining("/learning/mastery/topic_deriv/sessions"));
});
