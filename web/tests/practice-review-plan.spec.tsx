import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { addDays, format } from "date-fns";
import { afterEach, expect, it, vi } from "vitest";
import { ReviewPlanPanel } from "@/components/learning/practice/ReviewPlanPanel";
import { initI18n } from "@/i18n/init";
import { browserTimeZone } from "@/lib/datetime";

initI18n("en");

const plan = {
  version: 2, desired_retention: 0.9, daily_new_limit: null, balance: true, verify_stubborn: false,
  section_ids: [], exam_date: null, timezone: "UTC",
};
const chapters = [{ id: "b1-2", label: "Algebra" }, { id: "x2-5", label: "Derivatives" }];
const date = format(addDays(new Date(), 7), "yyyy-MM-dd");

afterEach(() => vi.restoreAllMocks());

it("saves a focused exam plan with a zero new-question limit and a browser time zone", async () => {
  const refresh = vi.fn();
  const send = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ ...plan, version: 3 }));
  render(<ReviewPlanPanel plan={plan} chapters={chapters} onRefresh={refresh} />);
  fireEvent.click(screen.getByRole("button", { name: /Review plan/ }));
  fireEvent.change(screen.getByLabelText("Target retention (%)"), { target: { value: "96" } });
  fireEvent.change(screen.getByLabelText("Daily new question limit"), { target: { value: "0" } });
  fireEvent.click(screen.getByLabelText("Spread reviews across nearby days"));
  fireEvent.click(screen.getByLabelText("Require a correct variant after 3 review lapses"));
  fireEvent.change(screen.getByLabelText("Exam date"), { target: { value: date } });
  fireEvent.click(screen.getByLabelText("Derivatives"));
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByText("Saved");
  expect(refresh).toHaveBeenCalledTimes(1);
  const [url, request] = send.mock.calls[0];
  expect(String(url)).toContain("/api/question-notebook/practice/plan");
  expect(request?.method).toBe("PUT");
  expect(JSON.parse(String(request?.body))).toEqual({
    ...plan, desired_retention: 0.96, balance: false, verify_stubborn: true, daily_new_limit: 0, exam_date: date,
    section_ids: ["x2-5"], timezone: browserTimeZone(),
  });
});

it("keeps stale drafts visible until reload and clears the syllabus when cancelling a sprint", async () => {
  const refresh = vi.fn();
  const send = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({}, { status: 409 }));
  render(<ReviewPlanPanel plan={{ ...plan, exam_date: date, section_ids: ["b1-2"] }}
    chapters={chapters} remainingSprint={3} onRefresh={refresh} />);
  fireEvent.click(screen.getByRole("button", { name: /Exam sprint · 3 remaining/ }));
  expect(screen.getByLabelText("Algebra")).toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: "Remove exam date" }));
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("another tab");
  expect(JSON.parse(String(send.mock.calls[0][1]?.body))).toMatchObject({ exam_date: null, section_ids: [] });
  expect(screen.getByLabelText("Exam date")).toHaveValue("");
  fireEvent.click(screen.getByRole("button", { name: "Reload" }));
  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
