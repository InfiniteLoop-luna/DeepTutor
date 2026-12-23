import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { TodayReviewFilters } from "@/components/learning/practice/TodayReviewFilters";
import { initI18n } from "@/i18n/init";
import type { PracticeQueueFilter } from "@/lib/practice-api";

initI18n("en");

const PREFIX = "/api/question-notebook";

function mockPracticeEndpoints(total = 3) {
  const queueRequests: URLSearchParams[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
    const url = new URL(String(input), "http://localhost");
    if (url.pathname === `${PREFIX}/practice/queue/count`) {
      queueRequests.push(url.searchParams);
      const focused = url.searchParams.get("error_cause");
      const count = focused ? 1 : total;
      return Response.json({ total: count, round_count: Math.min(count, 20) });
    }
    if (url.pathname === `${PREFIX}/categories`) return Response.json([]);
    if (url.pathname === `${PREFIX}/curriculum`) return Response.json({ edition: "", volumes: [] });
    return Response.json({});
  });
  return queueRequests;
}

beforeEach(() => {
  vi.restoreAllMocks();
});
afterEach(() => {
  vi.restoreAllMocks();
});

const summary = {
  total: 3, due: 3, overdue: 2, stubborn_due: 2, mistakes: 3, reviewed_today: 0,
  day_end: 0, timezone: "UTC", next_due_at: null,
};

function Harness({ onStart }: { onStart?: (roundCount: number) => void }) {
  const [value, setValue] = useState<PracticeQueueFilter>({ priority: "overdue" });
  return (
    <TodayReviewFilters value={value} summary={summary} onChange={setValue} onStart={onStart} />
  );
}

it.each([3, 21, 101])("previews all %i matching questions and starts only this round", async total => {
  const countRequests = mockPracticeEndpoints(total);
  const started = vi.fn();
  render(<Harness onStart={started} />);

  expect(await screen.findByText(`Matching questions: ${total}`)).toBeInTheDocument();
  expect(countRequests).toHaveLength(1);
  const round = Math.min(total, 20);
  fireEvent.click(screen.getByRole("button", { name: `Practice this round (${round})` }));
  expect(started).toHaveBeenCalledWith(round);
  expect(vi.mocked(fetch).mock.calls.map(([input]) => new URL(String(input), "http://localhost").pathname))
    .not.toContain(`${PREFIX}/practice/queue`);
});

it("narrows the live preview when a focus filter changes and reorders by stubbornness", async () => {
  const queueRequests = mockPracticeEndpoints();
  render(<Harness />);
  await screen.findByText("Matching questions: 3");

  // The stubborn-mistake toggle is a priority sort, not a scope filter.
  fireEvent.click(screen.getByRole("button", { name: /Stubborn mistakes first/ }));
  expect(screen.getByRole("button", { name: /Stubborn mistakes first/ })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  // The 2 due stubborn mistakes badge stays visible in the header.
  expect(screen.getByText("2")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Target focus" }));
  fireEvent.change(screen.getByLabelText("Target error cause"), {
    target: { value: "incomplete_cases" },
  });

  expect(await screen.findByText("Matching questions: 1")).toBeInTheDocument();
  const last = queueRequests.at(-1);
  expect(last?.get("error_cause")).toBe("incomplete_cases");

  fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
  expect(await screen.findByText("Matching questions: 3")).toBeInTheDocument();
  expect(queueRequests.at(-1)?.get("error_cause")).toBeNull();
});
