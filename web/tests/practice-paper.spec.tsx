import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { PracticePage } from "@/components/learning/practice/PracticePage";
import { initI18n } from "@/i18n/init";
import type { PracticePaper } from "@/lib/practice-api";

let query = "";
const push = vi.fn();
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(query),
  usePathname: () => "/learning/practice",
  useRouter: () => ({ push, replace: vi.fn() }),
}));
initI18n("en");
const paper: PracticePaper = {
  id: "paper-a",
  set_id: "set-a",
  name: "Algebra quiz",
  duration_minutes: 30,
  blueprint: {},
  items: [
    {
      entry_id: 21,
      points: 6,
      question: "Choose the roots",
      question_type: "single_choice",
      multiple_select: true,
      options: { A: "One", B: "Minus one" },
    },
    {
      entry_id: 17,
      points: 4,
      question: "Explain your method",
      question_type: "short_answer",
      multiple_select: false,
      options: {},
    },
  ],
};

beforeEach(() => {
  query = "dt_workspace=physics&paper=paper-a";
  push.mockClear();
});

it("opens a bookmarked snapshot without fetching live questions or exposing solutions before a check", async () => {
  const requests: string[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(String(input), "http://localhost");
    expect(url.searchParams.get("dt_workspace")).toBe("physics");
    requests.push(url.pathname);
    if (url.pathname.endsWith("/papers/paper-a")) return Response.json(paper);
    if (url.pathname.endsWith("/papers/paper-a/questions/21/check")) {
      expect(JSON.parse(String(init?.body))).toEqual({ answer: "B" });
      return Response.json({
        verdict: "partial",
        correct_answer: "A,B",
        explanation: "Both are roots",
        points: 6,
        earned_points: 3,
        matched_blanks: 1,
        total_blanks: 2,
      });
    }
    if (url.pathname.endsWith("/papers/paper-a/questions/17/check")) {
      return Response.json({
        verdict: null,
        correct_answer: "Factor first",
        explanation: "",
        points: 4,
        earned_points: null,
        matched_blanks: 0,
        total_blanks: 0,
      });
    }
    throw new Error(`Unexpected request: ${url.pathname}`);
  });
  render(<PracticePage />);
  expect(await screen.findByRole("heading", { name: "Algebra quiz" })).toBeVisible();
  expect(screen.getByText(/Suggested time · 30 min/)).toHaveTextContent("10 pts");
  expect(screen.getByRole("link", { name: "Back to practice sets" })).toHaveAttribute(
    "href",
    "/space/questions?view=sets&dt_workspace=physics"
  );
  expect(screen.queryByText("Both are roots")).toBeNull();
  const [choice, subjective] = screen.getAllByRole("listitem").map(node => within(node));
  fireEvent.click(choice.getByRole("checkbox", { name: /Minus one/ }));
  fireEvent.click(choice.getByRole("button", { name: "Check answer" }));
  expect(await choice.findByText("Both are roots")).toBeVisible();
  expect(choice.getByRole("status")).toHaveTextContent("Partially correct · 3 / 6");
  expect(subjective.queryByText("Factor first")).toBeNull();
  fireEvent.change(subjective.getByRole("textbox"), { target: { value: "My explanation" } });
  fireEvent.click(subjective.getByRole("button", { name: "Check answer" }));
  expect(await subjective.findByText("Factor first")).toBeVisible();
  expect(subjective.getByRole("status")).toHaveTextContent(
    "Compare your answer with the reference"
  );
  expect(requests).toHaveLength(3);
});

it("lets a learner submit every key of a multi-answer snapshot with a legacy single-choice label", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(String(input), "http://localhost");
    if (url.pathname.endsWith("/papers/paper-a")) return Response.json(paper);
    expect(url.pathname).toMatch(/\/papers\/paper-a\/questions\/21\/check$/);
    expect(JSON.parse(String(init?.body))).toEqual({ answer: "A,B" });
    return Response.json({
      verdict: "correct",
      correct_answer: "A,B",
      explanation: "Both are roots",
      points: 6,
      earned_points: 6,
      matched_blanks: 2,
      total_blanks: 2,
    });
  });
  render(<PracticePage />);
  const question = within((await screen.findAllByRole("listitem"))[0]);
  fireEvent.click(question.getByRole("checkbox", { name: /Minus one/ }));
  fireEvent.click(question.getByRole("checkbox", { name: /One/ }));
  fireEvent.click(question.getByRole("button", { name: "Check answer" }));
  expect(await question.findByRole("status")).toHaveTextContent("Correct · 6 / 6");
});

it("offers saved paper links after the original set is deleted and paginates its history", async () => {
  query = "view=sets&dt_workspace=physics";
  vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
    const url = new URL(String(input), "http://localhost");
    if (url.pathname.endsWith("/papers")) {
      const offset = Number(url.searchParams.get("offset"));
      return Response.json({
        total: 11,
        items: [
          {
            id: offset ? "older" : "latest",
            set_id: "deleted",
            name: offset ? "Archived quiz" : "Latest quiz",
            created_at: 1000,
            question_count: 2,
          },
        ],
      });
    }
    if (url.pathname.endsWith("/exams")) return Response.json({ total: 0, items: [] });
    if (url.pathname.endsWith("/sets")) return Response.json([]);
    return Response.json({ total: 0, mistakes: 0 });
  });
  render(<PracticePage mode="library" />);
  expect(await screen.findByRole("link", { name: /Latest quiz/ })).toHaveAttribute(
    "href",
    "/learning/practice?paper=latest&dt_workspace=physics"
  );
  fireEvent.click(screen.getByRole("button", { name: "Next page" }));
  expect(await screen.findByRole("link", { name: /Archived quiz/ })).toHaveAttribute(
    "href",
    "/learning/practice?paper=older&dt_workspace=physics"
  );
  expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();
});

it("resumes an exam from history and confirms its duration before creating a new timed attempt", async () => {
  query = "view=sets&dt_workspace=physics";
  const start = vi.fn();
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(String(input), "http://localhost");
    const set = { id: "set-a", name: paper.name, entry_ids: [21, 17] };
    if (url.pathname.endsWith("/sets")) return Response.json([set]);
    if (url.pathname.endsWith("/sets/set-a")) {
      return Response.json({ ...set, version: 3, duration_minutes: 30, blueprint: {}, items: paper.items });
    }
    if (url.pathname.endsWith("/sets/set-a/exams")) {
      start(JSON.parse(String(init?.body)));
      return Response.json({ id: "exam-new" });
    }
    if (url.pathname.endsWith("/exams")) {
      const row = { name: paper.name, question_count: 2, started_at: 100, deadline_at: 1900 };
      return Response.json({
        total: 2,
        items: [
          { ...row, id: "exam-active", submitted_at: null },
          { ...row, id: "exam-done", submitted_at: 1450 },
        ],
      });
    }
    if (url.pathname.endsWith("/papers")) return Response.json({ total: 0, items: [] });
    return Response.json({ total: 2, mistakes: 0 });
  });
  render(<PracticePage mode="library" />);
  expect(await screen.findByRole("link", { name: /Resume exam/ })).toHaveAttribute(
    "href", "/learning/practice?exam=exam-active&dt_workspace=physics"
  );
  expect(screen.getByRole("link", { name: /View report/ })).toHaveAttribute(
    "href", "/learning/practice?exam=exam-done&dt_workspace=physics"
  );
  fireEvent.click(screen.getByRole("button", { name: "Timed exam" }));
  const duration = await screen.findByRole("spinbutton", { name: "Duration (minutes)" });
  expect(duration).toHaveValue(30);
  expect(start).not.toHaveBeenCalled();
  fireEvent.change(duration, { target: { value: "12" } });
  fireEvent.click(screen.getByRole("button", { name: "Start exam" }));
  await waitFor(() =>
    expect(push).toHaveBeenCalledWith("/learning/practice?exam=exam-new&dt_workspace=physics")
  );
  expect(start).toHaveBeenCalledWith({ version: 3, request_id: expect.any(String), duration_minutes: 12 });
});

it("retries a lost open response using the original request ID and opens the workspace-scoped paper", async () => {
  query = "view=sets&dt_workspace=physics";
  const bodies: { request_id: string; version: number }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(String(input), "http://localhost");
    const set = { id: "set-a", name: paper.name, entry_ids: [21, 17] };
    if (url.pathname.endsWith("/sets")) return Response.json([set]);
    if (url.pathname.endsWith("/sets/set-a"))
      return Response.json({
        ...set,
        version: 3,
        duration_minutes: 30,
        blueprint: {},
        items: paper.items,
      });
    if (url.pathname.endsWith("/sets/set-a/papers")) {
      bodies.push(JSON.parse(String(init?.body)));
      return bodies.length === 1
        ? Response.json({ detail: "Try again" }, { status: 503 })
        : Response.json(paper);
    }
    if (url.pathname.endsWith("/exams")) return Response.json({ total: 0, items: [] });
    if (url.pathname.endsWith("/papers")) return Response.json({ total: 0, items: [] });
    return Response.json({ total: 2, mistakes: 0 });
  });
  render(<PracticePage mode="library" />);
  const open = await screen.findByRole("button", { name: /open paper/i });
  fireEvent.click(open);
  await waitFor(() => {
    expect(bodies).toHaveLength(1);
    expect(open).toBeEnabled();
  });
  fireEvent.click(open);
  await waitFor(() =>
    expect(push).toHaveBeenCalledWith("/learning/practice?paper=paper-a&dt_workspace=physics")
  );
  expect(bodies[0]).toEqual({ request_id: expect.any(String), version: 3 });
  expect(bodies[1]).toEqual(bodies[0]);
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  await waitFor(() => expect(bodies).toHaveLength(3));
  expect(bodies[2].request_id).not.toBe(bodies[0].request_id);
});
