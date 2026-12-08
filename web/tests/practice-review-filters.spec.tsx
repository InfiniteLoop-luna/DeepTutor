import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { TodayReviewFilters } from "@/components/learning/practice/TodayReviewFilters";
import { initI18n } from "@/i18n/init";
import type { PracticeQueueFilter } from "@/lib/practice-api";

initI18n("en");

const PREFIX = "/api/question-notebook";

function mockPracticeEndpoints() {
  const queueRequests: URLSearchParams[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
    const url = new URL(String(input), "http://localhost");
    if (url.pathname === `${PREFIX}/practice/queue`) {
      queueRequests.push(url.searchParams);
      // A focused error-cause filter only matches one question; the unfiltered
      // due queue has three.
      const focused = url.searchParams.get("error_cause");
      const rows = focused ? [{}] : [{}, {}, {}];
      return Response.json(rows);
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

function Harness({ onStart }: { onStart?: () => void }) {
  const [value, setValue] = useState<PracticeQueueFilter>({ priority: "overdue" });
  return (
    <TodayReviewFilters value={value} stubbornDue={2} onChange={setValue} onStart={onStart} />
  );
}

it("previews the number of due questions and starts a round from the filter bar", async () => {
  const queueRequests = mockPracticeEndpoints();
  const started = vi.fn();
  render(<Harness onStart={started} />);

  expect(await screen.findByText("3 matching questions")).toBeInTheDocument();
  expect(queueRequests.at(-1)?.get("priority")).toBe("overdue");

  fireEvent.click(screen.getByRole("button", { name: "Practice 3 matching" }));
  expect(started).toHaveBeenCalledTimes(1);
});

it("narrows the live preview when a focus filter changes and reorders by stubbornness", async () => {
  const queueRequests = mockPracticeEndpoints();
  render(<Harness />);
  await screen.findByText("3 matching questions");

  // The stubborn-mistake toggle is a priority sort, not a scope filter.
  fireEvent.click(screen.getByRole("button", { name: /Stubborn mistakes first/ }));
  await waitFor(() =>
    expect(queueRequests.at(-1)?.get("priority")).toBe("stubborn"),
  );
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

  expect(await screen.findByText("1 matching questions")).toBeInTheDocument();
  const last = queueRequests.at(-1);
  expect(last?.get("error_cause")).toBe("incomplete_cases");
  expect(last?.get("priority")).toBe("stubborn");

  fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
  expect(await screen.findByText("3 matching questions")).toBeInTheDocument();
  expect(queueRequests.at(-1)?.get("error_cause")).toBeNull();
  expect(queueRequests.at(-1)?.get("priority")).toBe("stubborn");
});
