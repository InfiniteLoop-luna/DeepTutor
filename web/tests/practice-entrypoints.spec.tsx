import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import SpaceQuestionsPage from "@/app/(shell)/(utility)/space/questions/page";
import PracticeRoutePage from "@/app/(shell)/(workspace)/learning/practice/page";
import { initI18n } from "@/i18n/init";
import * as api from "@/lib/practice-api";

const replace = vi.fn();
let routeQuery = "";
vi.mock("next/navigation", () => ({
  usePathname: () => "/learning/practice",
  useSearchParams: () => new URLSearchParams(routeQuery),
  useRouter: () => ({ replace }),
}));
vi.mock("@/components/space/question-bank", () => ({
  QuestionBankSection: ({
    mistakesOnly,
    onPractice,
  }: {
    mistakesOnly: boolean;
    onPractice?: (ids: number[]) => void;
  }) => (
    <div>
      {mistakesOnly ? "Stored mistakes" : "Stored questions"}
      {onPractice && <button onClick={() => onPractice([1])}>Practice this page</button>}
    </div>
  ),
}));
vi.mock("@/lib/practice-api", async original => ({
  ...(await original<typeof api>()),
  getPracticeSummary: vi.fn(),
  getPracticeQueueCount: vi.fn(),
  getPracticeQueue: vi.fn(),
  getPracticeQuestion: vi.fn(),
  getPracticeAnalytics: vi.fn(),
  listPracticeSets: vi.fn(),
  listPracticePapers: vi.fn(),
  listPracticeExams: vi.fn(),
  getPracticeWorksheet: vi.fn(),
}));
initI18n("en");
beforeEach(() => {
  routeQuery = "workspace=work-a&view=mistakes";
  vi.clearAllMocks();
  vi.mocked(api.listPracticeSets).mockResolvedValue([{ id: "quiz", name: "Weekly quiz", entry_ids: [1] }]);
  vi.mocked(api.listPracticePapers).mockResolvedValue({ total: 0, items: [] });
  vi.mocked(api.listPracticeExams).mockResolvedValue({ total: 0, items: [] });
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    }
  );
  vi.mocked(api.getPracticeSummary).mockResolvedValue({
    total: 67,
    mistakes: 42,
    due: 38,
    overdue: 38,
    reviewed_today: 4,
    next_due_at: null,
    day_end: 100,
    timezone: "UTC",
  });
  vi.mocked(api.getPracticeAnalytics).mockResolvedValue({
    timezone: "UTC",
    days: 30,
    start_date: "2026-09-19",
    end_date: "2026-09-19",
    updated_at: 100,
    totals: { questions: 2, mistakes: 1, reviews: 4 },
    daily: [{ date: "2026-09-19", questions: 2, mistakes: 1, reviews: 4 }],
    sources: [],
  });
  vi.mocked(api.getPracticeQueueCount).mockResolvedValue({ total: 38, round_count: 20 });
});

it("keeps Learning Space in its own collection route with imports and no daily review panels", async () => {
  render(<SpaceQuestionsPage />);
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Question Bank");
  expect(await screen.findByRole("tab", { name: "Mistakes42" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
  expect(screen.getByText("Stored mistakes")).toBeVisible();
  expect(screen.queryByRole("region", { name: "Practice activity" })).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Today's review" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Practice this page" })).toBeVisible();
  expect(api.getPracticeAnalytics).not.toHaveBeenCalled();
  expect(api.getPracticeSummary).toHaveBeenCalledWith();

  fireEvent.click(screen.getByRole("button", { name: "Import mistakes" }));
  expect(screen.getByRole("combobox", { name: "Import into" })).toHaveValue("mistakes");
  expect(screen.getByRole("button", { name: "Upload photos" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Spreadsheet or JSON" }));
  expect(screen.getByLabelText(/Choose a question file/)).toBeVisible();
  fireEvent.click(screen.getByRole("tab", { name: "Question Bank67" }));
  expect(replace).toHaveBeenLastCalledWith(
    "/space/questions?workspace=work-a&view=bank",
    { scroll: false }
  );
});

it("opens daily review in Personalized Learning", async () => {
  render(<PracticeRoutePage />);
  expect(await screen.findByRole("heading", { level: 1 })).toHaveTextContent("Practice");
  expect(await screen.findByRole("region", { name: "Today's review" })).toBeVisible();
  expect(screen.getByRole("button", { name: "Start today's review" })).toBeEnabled();
  expect(screen.getByRole("link", { name: /Get exercises from study materials/ })).toHaveAttribute(
    "href", "/learning/practice?view=local"
  );
  expect(api.getPracticeSummary).toHaveBeenCalledWith();
});


const question: api.PracticeQuestion = {
  entry: {
    id: 1, session_id: "lesson", session_title: "Lesson", turn_id: "", question_id: "q1",
    question: "Which ocean?", question_type: "single_choice", options: { A: "Pacific", B: "Atlantic" },
    correct_answer: "B", explanation: "Reference explanation", difficulty: "", user_answer: "",
    source: "deep_question", material_id: "", material_title: "", section_id: "", section_title: "",
    score_trend: "new", is_correct: false, resolved: false, bookmarked: false, followup_session_id: "", created_at: 1, updated_at: 1,
  },
  state: { version: 2, review_count: 1, is_mistake: true, due_at: 100 },
};

it("starts a set linked from a chat card once and keeps its workspace on return", async () => {
  routeQuery = "view=sets&set=quiz&dt_workspace=work-a&action=practice";
  vi.mocked(api.getPracticeQuestion).mockResolvedValue(question);
  const page = render(<SpaceQuestionsPage />);
  expect(await screen.findByRole("button", { name: "Back to library" })).toBeVisible();
  expect(replace).toHaveBeenCalledWith("/space/questions?view=sets&set=quiz&dt_workspace=work-a", { scroll: false });
  routeQuery = "view=sets&set=quiz&dt_workspace=work-a";
  page.rerender(<SpaceQuestionsPage />);
  fireEvent.click(screen.getByRole("button", { name: "Back to library" }));
  expect(await screen.findByRole("button", { name: "Open paper" })).toBeVisible();
  expect(api.getPracticeQuestion).toHaveBeenCalledTimes(1);
});

it("opens a printable set from a chat card with the solution initially hidden", async () => {
  routeQuery = "view=sets&set=quiz&dt_workspace=work-a&action=print";
  vi.mocked(api.getPracticeWorksheet).mockResolvedValue({
    name: "Weekly quiz", duration_minutes: 20, items: [{ ...question.entry, points: 2.5 }],
  });
  render(<SpaceQuestionsPage />);
  const dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveTextContent("Weekly quiz");
  expect(dialog).toHaveTextContent("2.5 pts");
  expect(dialog).toHaveTextContent("Suggested time · 20 min");
  expect(dialog).toHaveTextContent("Which ocean?");
  expect(dialog).not.toHaveTextContent("Reference explanation");
  fireEvent.click(screen.getByRole("checkbox", { name: "Include answers and explanations" }));
  expect(dialog).toHaveTextContent("Reference explanation");
  expect(api.getPracticeWorksheet).toHaveBeenCalledWith("quiz");
});

it.each([
  { total: 21, deepLink: false },
  { total: 101, deepLink: true },
])("starts the previewed 20-question round from $total matches", async ({ total, deepLink }) => {
  // A practice deep link returns to the collection's daily-review panel when closed.
  if (deepLink) routeQuery += "&question=1";
  vi.mocked(api.getPracticeQuestion).mockResolvedValue(question);
  vi.mocked(api.getPracticeQueueCount).mockResolvedValue({ total, round_count: 20 });
  vi.mocked(api.getPracticeQueue).mockResolvedValue(
    Array.from({ length: 20 }, (_, i) => ({ ...question, entry: { ...question.entry, id: i + 1 } }))
  );
  render(<PracticeRoutePage />);
  if (deepLink) {
    fireEvent.click(await screen.findByRole("button", { name: "Back to practice" }));
  }
  expect(await screen.findByText(`Matching questions: ${total}`)).toBeVisible();
  expect(api.getPracticeQueue).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: /Stubborn mistakes first/ }));
  fireEvent.click(screen.getByRole("button", { name: "Practice this round (20)" }));
  expect(await screen.findByText("20 remaining")).toBeVisible();
  expect(api.getPracticeQueue).toHaveBeenCalledWith({ priority: "stubborn", limit: 20 });
});

it("starts manual practice from the collection and returns to the same mistakes view", async () => {
  vi.mocked(api.getPracticeQuestion).mockResolvedValue(question);
  render(<SpaceQuestionsPage />);
  await screen.findByRole("tab", { name: "Mistakes42" });
  fireEvent.click(screen.getByRole("button", { name: "Practice this page" }));
  expect(await screen.findByRole("button", { name: "Back to library" })).toBeVisible();
  expect(api.getPracticeQuestion).toHaveBeenCalledWith(1, undefined);
  expect(screen.queryByText("Stored mistakes")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Back to library" }));
  expect(await screen.findByText("Stored mistakes")).toBeVisible();
  expect(screen.getByRole("tab", { name: "Mistakes42" })).toHaveAttribute("aria-selected", "true");
  expect(replace).not.toHaveBeenCalled();
  expect(api.getPracticeSummary).toHaveBeenLastCalledWith();
});
