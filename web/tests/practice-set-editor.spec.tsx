import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { PracticeSets } from "@/components/space/question-bank/PracticeSets";
import { initI18n } from "@/i18n/init";
import { listNotebookEntries, type NotebookEntry } from "@/lib/notebook-api";
import * as api from "@/lib/practice-api";

vi.mock("@/lib/practice-api", async original => ({
  ...(await original<typeof api>()),
  listPracticeSets: vi.fn(),
  getPracticeSet: vi.fn(),
  updatePracticeSet: vi.fn(),
}));
vi.mock("@/lib/notebook-api", () => ({ listNotebookEntries: vi.fn() }));
initI18n("en");

const detail: api.PracticeSetDetail = {
  id: "set-1",
  name: "Algebra",
  version: 4,
  duration_minutes: null,
  entry_ids: [1, 2],
  blueprint: { sections: ["algebra"] },
  items: [
    { entry_id: 1, points: 2, question: "Factor x squared" },
    { entry_id: 2, points: 3, question: "Expand this product" },
  ],
};
const bankEntry: NotebookEntry = {
  id: 3,
  session_id: "",
  session_title: "",
  turn_id: "",
  question_id: "q3",
  question: "Graph the curve",
  question_type: "short_answer",
  options: {},
  correct_answer: "",
  explanation: "",
  difficulty: "",
  user_answer: "",
  source: "deep_question",
  material_id: "",
  material_title: "",
  section_id: "",
  section_title: "",
  score_trend: "new",
  is_correct: false,
  resolved: false,
  bookmarked: false,
  followup_session_id: "",
  created_at: 0,
  updated_at: 0,
};

beforeEach(() => {
  vi.mocked(api.listPracticeSets).mockResolvedValue([detail]);
  vi.mocked(api.getPracticeSet).mockResolvedValue(detail);
  vi.mocked(api.updatePracticeSet).mockResolvedValue({ ...detail, version: 5 });
  vi.mocked(listNotebookEntries).mockImplementation(async ({ search } = {}) =>
    search === "curve" ? { items: [bankEntry], total: 1 } : { items: [], total: 0 }
  );
});

async function edit() {
  render(<PracticeSets onStart={vi.fn()} onOpenPaper={vi.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: "Edit practice set" }));
  return within(await screen.findByRole("dialog"));
}
const rows = () => within(screen.getByRole("list", { name: "Questions" })).getAllByRole("listitem");

it("saves ordered membership, fractional points, time and blueprint while preserving other blueprint fields", async () => {
  const dialog = await edit();
  fireEvent.change(dialog.getByLabelText("Practice set name"), { target: { value: "Friday" } });
  fireEvent.change(dialog.getByLabelText("Suggested time (minutes)"), { target: { value: "25" } });
  fireEvent.change(dialog.getByLabelText("Blueprint notes"), {
    target: { value: "Review factoring" },
  });
  fireEvent.click(dialog.getByRole("button", { name: "Add questions" }));
  fireEvent.change(dialog.getByRole("searchbox"), { target: { value: "curve" } });
  fireEvent.click(await dialog.findByRole("button", { name: "Graph the curve" }));
  expect(listNotebookEntries).toHaveBeenCalledWith({ search: "curve", limit: 10, offset: 0 });
  expect(dialog.getByRole("button", { name: "Graph the curve" })).toBeDisabled();

  fireEvent.click(within(rows()[0]).getByRole("button", { name: "Remove" }));
  fireEvent.click(within(rows()[1]).getByRole("button", { name: "Move up" }));
  expect(rows()[0]).toHaveTextContent("Graph the curve");
  fireEvent.change(within(rows()[0]).getByRole("spinbutton"), { target: { value: "1.5" } });
  fireEvent.click(dialog.getByRole("button", { name: "Save changes" }));
  await waitFor(() =>
    expect(api.updatePracticeSet).toHaveBeenCalledWith(detail.id, {
      name: "Friday",
      version: 4,
      duration_minutes: 25,
      blueprint: { sections: ["algebra"], notes: "Review factoring" },
      items: [
        { entry_id: 3, points: 1.5 },
        { entry_id: 2, points: 3 },
      ],
    })
  );
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
});

it("reorders by drag and drop and rejects a zero score or an empty set", async () => {
  const dialog = await edit();
  const transfer = new Map<string, string>();
  const dataTransfer = {
    types: [] as string[],
    setData: (type: string, value: string) => transfer.set(type, value),
    getData: (type: string) => transfer.get(type) ?? "",
  };
  fireEvent.dragStart(rows()[1].querySelector("[draggable]")!, { dataTransfer });
  dataTransfer.types = [...transfer.keys()];
  fireEvent.dragOver(rows()[0], { dataTransfer });
  fireEvent.drop(rows()[0], { dataTransfer });
  expect(rows()[0]).toHaveTextContent("Expand this product");
  const points = within(rows()[0]).getByRole("spinbutton");
  expect(points).toHaveValue(3);
  fireEvent.change(points, { target: { value: "0" } });
  const save = dialog.getByRole("button", { name: "Save changes" });
  expect(save).toBeDisabled();
  fireEvent.click(within(rows()[0]).getByRole("button", { name: "Remove" }));
  expect(save).toBeEnabled();
  fireEvent.click(within(rows()[0]).getByRole("button", { name: "Remove" }));
  expect(save).toBeDisabled();
  expect(api.updatePracticeSet).not.toHaveBeenCalled();
});

it("retains the draft on a conflict and saves against the current revision after an explicit reload", async () => {
  vi.mocked(api.updatePracticeSet).mockRejectedValueOnce(
    new api.PracticeRequestError("Conflict", 409)
  );
  const dialog = await edit();
  fireEvent.change(dialog.getByLabelText("Practice set name"), {
    target: { value: "Local draft" },
  });
  fireEvent.click(dialog.getByRole("button", { name: "Save changes" }));
  expect(await dialog.findByRole("alert")).toHaveTextContent("This set has changed");
  expect(dialog.getByLabelText("Practice set name")).toHaveValue("Local draft");
  expect(dialog.getByRole("button", { name: "Save changes" })).toBeDisabled();
  vi.mocked(api.getPracticeSet).mockResolvedValueOnce({
    ...detail,
    name: "Remote changes",
    version: 5,
  });
  fireEvent.click(dialog.getByRole("button", { name: "Discard draft and reload" }));
  await screen.findByDisplayValue("Remote changes");
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  await waitFor(() =>
    expect(api.updatePracticeSet).toHaveBeenLastCalledWith(
      detail.id,
      expect.objectContaining({
        name: "Remote changes",
        version: 5,
      })
    )
  );
});

it("starts ordinary practice directly and opens a paper using the latest set revision", async () => {
  const onStart = vi.fn();
  const onOpenPaper = vi.fn().mockResolvedValue(undefined);
  render(<PracticeSets onStart={onStart} onOpenPaper={onOpenPaper} />);
  fireEvent.click(await screen.findByRole("button", { name: "Start practice set" }));
  expect(onStart).toHaveBeenCalledWith([1, 2]);
  expect(api.getPracticeSet).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Open paper" }));
  await waitFor(() => expect(onOpenPaper).toHaveBeenCalledWith(detail.id, detail.version));
});
