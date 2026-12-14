import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { PracticeSets } from "@/components/space/question-bank/PracticeSets";
import { initI18n } from "@/i18n/init";
import type { PracticeAssembly, PracticeBlueprint } from "@/lib/practice-api";

initI18n("en");

const item = {
  question: "Factor the expression",
  question_type: "short_answer",
  difficulty: "medium",
  is_variant: false,
  points: 1,
  entry_id: 72,
};
const preview: PracticeAssembly = {
  id: null,
  name: "Quiz",
  items: [item],
  requested: 2,
  missing: 1,
  missing_types: {},
  missing_difficulties: {},
  generated_count: 0,
  warnings: [],
};
const catalog = {
  edition: "Math",
  volumes: [
    {
      id: "v1",
      title: "Math I",
      chapters: [
        {
          id: "ch1",
          number: "1",
          title: "Algebra",
          sections: [
            { id: "s1", number: "1.1", title: "Factors" },
            { id: "s2", number: "1.2", title: "Powers" },
          ],
        },
      ],
    },
  ],
};
interface AssemblyCall {
  blueprint: PracticeBlueprint;
  request_id?: string;
  timezone: string;
  save: boolean;
}
let calls: AssemblyCall[];
let respond: (request: AssemblyCall) => Response;
beforeEach(() => {
  calls = [];
  respond = () => Response.json(preview);
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path.endsWith("/practice/sets")) return Response.json([]);
    if (path.endsWith("/curriculum")) return Response.json(catalog);
    if (path.endsWith("/practice/sets/assemble") && init?.method === "POST") {
      const request = JSON.parse(String(init.body)) as AssemblyCall;
      calls.push(request);
      return respond(request);
    }
    throw new Error(`Unexpected request ${path}`);
  });
});

async function open(onStart = vi.fn()) {
  render(<PracticeSets onStart={onStart} onOpenPaper={vi.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: "Build a practice set" }));
  const dialog = within(screen.getByRole("dialog"));
  await dialog.findByRole("option", { name: "1.1 Factors" });
  return dialog;
}

it("previews a chapter assessment from an empty set list and preserves the selected sections when going back", async () => {
  respond = () =>
    Response.json({
      ...preview,
      requested: 17,
      missing: 16,
      missing_types: { single_choice: 8, multi_choice: 3, fill_blank: 3, short_answer: 2 },
      missing_difficulties: { easy: 5, medium: 8, hard: 3 },
    });
  const dialog = await open();
  fireEvent.change(dialog.getByLabelText("Preset"), { target: { value: "chapter" } });
  const submit = dialog.getByRole("button", { name: "Preview" });
  expect(submit).toBeDisabled();
  const selector = dialog.getByRole("combobox", { name: "Textbook section" });
  fireEvent.change(selector, { target: { value: "s1" } });
  fireEvent.change(selector, { target: { value: "s2" } });
  fireEvent.change(dialog.getByLabelText("Suggested time (minutes)"), { target: { value: "45" } });
  fireEvent.change(dialog.getByLabelText("Practice set name"), { target: { value: "Friday" } });
  fireEvent.click(submit);
  expect(await dialog.findByText("Short by 16")).toBeVisible();
  expect(dialog.getByText("Single Choice × 8")).toBeVisible();
  expect(dialog.getByText("Hard × 3")).toBeVisible();
  expect(dialog.getByText("Factor the expression")).toBeVisible();
  expect(calls).toHaveLength(1);
  expect(calls[0]).toMatchObject({
    timezone: expect.any(String),
    save: false,
    blueprint: {
      name: "Friday",
      preset: "chapter",
      section_ids: ["s1", "s2"],
      duration_minutes: 45,
      type_counts: { single_choice: 8, multi_choice: 3, fill_blank: 3, short_answer: 3 },
      difficulty_weights: { easy: 3, medium: 5, hard: 2 },
      generate_variants: false,
      use_variants: false,
    },
  });
  expect(calls[0].blueprint.count).toBeUndefined();
  fireEvent.click(dialog.getByRole("button", { name: "Back" }));
  expect(dialog.getByDisplayValue("Friday")).toBeVisible();
  fireEvent.click(await dialog.findByRole("button", { name: /Remove.*Factors/ }));
  fireEvent.click(dialog.getByLabelText("Set counts by question type"));
  fireEvent.click(dialog.getByLabelText("Difficulty ratio"));
  fireEvent.click(dialog.getByLabelText(/Fill gaps with related variants/));
  fireEvent.click(dialog.getByRole("button", { name: "Preview" }));
  await dialog.findByText("Short by 16");
  expect(calls[1].blueprint).toMatchObject({ count: 10, section_ids: ["s2"], use_variants: true });
  expect(calls[1].blueprint.type_counts).toBeUndefined();
  expect(calls[1].blueprint.difficulty_weights).toBeUndefined();
});

it("requires causes for focused practice and uses the same ID on save retry before starting the actual saved questions", async () => {
  const start = vi.fn();
  const dialog = await open(start);
  fireEvent.change(dialog.getByLabelText("Preset"), { target: { value: "weakness" } });
  const submit = dialog.getByRole("button", { name: "Preview" });
  expect(submit).toBeDisabled();
  fireEvent.click(dialog.getByLabelText("Incomplete Cases"));
  fireEvent.click(dialog.getByLabelText("Calculation Slip"));
  fireEvent.change(dialog.getByLabelText("Question count"), { target: { value: "2" } });
  fireEvent.click(submit);
  const save = await dialog.findByRole("button", { name: "Save practice set" });
  expect(calls[0].blueprint.error_causes).toEqual(["incomplete_cases", "calculation_slip"]);
  expect(calls[0].request_id).toBeUndefined();
  expect(calls[0].blueprint.generate_variants).toBe(false);
  fireEvent.click(dialog.getByLabelText(/let AI generate/));
  respond = () => Response.json({ detail: "Retry the request" }, { status: 503 });
  fireEvent.click(save);
  expect(await dialog.findByRole("alert")).toHaveTextContent("Retry the request");
  respond = () =>
    Response.json({
      ...preview,
      id: "new-set",
      missing: 0,
      generated_count: 1,
      items: [item, { ...item, entry_id: 103, is_variant: true, question: "Related question" }],
    });
  fireEvent.click(dialog.getByRole("button", { name: "Save practice set" }));
  fireEvent.click(await dialog.findByRole("button", { name: "Start practice set" }));
  expect(calls[1]).toMatchObject({
    save: true,
    request_id: expect.any(String),
    blueprint: { count: 2, generate_variants: true, use_variants: true, preset: "weakness" },
  });
  expect(calls[2]).toEqual(calls[1]);
  expect(start).toHaveBeenCalledWith([72, 103]);
  expect(dialog.queryByRole("button", { name: "Save practice set" })).toBeNull();
});

it("keeps an empty weekly preview read-only until the user explicitly enables AI generation", async () => {
  respond = () => Response.json({ ...preview, requested: 10, items: [], missing: 10 });
  const dialog = await open();
  fireEvent.click(dialog.getByRole("button", { name: "Preview" }));
  const save = await dialog.findByRole("button", { name: "Save practice set" });
  expect(save).toBeDisabled();
  expect(calls[0].blueprint).toMatchObject({
    preset: "weekly",
    generate_variants: false,
    count: 10,
  });
  fireEvent.click(dialog.getByLabelText(/let AI generate/));
  expect(save).toBeEnabled();
  fireEvent.click(save);
  await waitFor(() => expect(calls).toHaveLength(2));
  expect(dialog.queryByText("Practice set saved")).toBeNull();
  expect(dialog.queryByRole("button", { name: "Start practice set" })).toBeNull();
});

it("previews existing variants on demand and saves the set without AI or a second list fetch", async () => {
  const dialog = await open();
  fireEvent.change(dialog.getByLabelText("Preset"), { target: { value: "custom" } });
  fireEvent.change(dialog.getByLabelText("Question count"), { target: { value: "2" } });
  fireEvent.click(dialog.getByRole("button", { name: "Preview" }));
  await dialog.findByText("Short by 1");
  respond = request =>
    Response.json({
      ...preview,
      id: request.save ? "saved" : null,
      items: [
        item,
        { ...item, entry_id: 89, question: "From a previous exercise", is_variant: true },
      ],
      missing: 0,
    });
  fireEvent.click(dialog.getByLabelText(/Fill gaps with related variants/));
  expect(await dialog.findByText("From a previous exercise")).toBeVisible();
  expect(dialog.queryByText("Short by 1")).toBeNull();
  expect(dialog.queryByLabelText(/let AI generate/)).toBeNull();
  fireEvent.click(dialog.getByRole("button", { name: "Save practice set" }));
  await dialog.findByText("Practice set saved");
  expect(
    calls.map(call => [call.save, call.blueprint.use_variants, call.blueprint.generate_variants])
  ).toEqual([
    [false, false, false],
    [false, true, false],
    [true, true, false],
  ]);
  fireEvent.click(dialog.getByText("Close"));
  expect(screen.getByRole("heading", { name: "Quiz" })).toBeVisible();
  expect(screen.getByRole("button", { name: "Print / PDF" })).toBeEnabled();
});
