import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import QuestionLessonDialog from "@/components/video-lesson/QuestionLessonDialog";
import { initI18n } from "@/i18n/init";
import type { QuestionLessonView } from "@/lib/question-lesson-api";

initI18n("en");

function sampleLessonView(): QuestionLessonView {
  return {
    stale: false,
    has_explanation: true,
    needs_figure: false,
    pdf_sources: [],
    lesson: {
      entry_id: 42,
      version: "v1",
      language: "en",
      source: "ai",
      reference_answer: "$x \\in [-1, 1]$",
      textbook: "必修第一册 · 第三章 函数的概念与性质",
      has_figure: true,
      figure_page: null,
      pdf_sources: [],
      scenes: [
        {
          id: "s1",
          kind: "question",
          state: "ready",
          beats: [
            {
              id: "s1-1",
              markdown: "Solve the inequality $x^2 - 1 \\le 0$.",
              narration: "Solve the inequality.",
              frames: 90,
              captions: [],
              recording: "",
            },
          ],
        },
        {
          id: "s2",
          kind: "step",
          state: "ready",
          title: "Factor the quadratic",
          beats: [
            {
              id: "s2-1",
              markdown: "Factor into $(x-1)(x+1) \\le 0$.",
              narration: "Factor into two linear terms.",
              frames: 90,
              captions: [],
              recording: "",
              visual: {
                kind: "flow",
                nodes: ["$x^2 - 1 \\le 0$", "$(x-1)(x+1) \\le 0$", "$-1 \\le x \\le 1$"],
              },
            },
          ],
        },
        {
          id: "s3",
          kind: "answer",
          state: "ready",
          title: "Final interval",
          beats: [
            {
              id: "s3-1",
              markdown: "Therefore the solution set is $[-1, 1]$.",
              narration: "The solution set is from -1 to 1.",
              frames: 90,
              captions: [],
              recording: "",
              interval: {
                low: "-1",
                high: "1",
                variable: "x",
                low_closed: true,
                high_closed: true,
              },
            },
          ],
        },
      ],
    },
  };
}

it("prints the AI illustrated solution with toggles for question and diagrams", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async () => Response.json(sampleLessonView()));
  const printed = vi.spyOn(window, "print").mockImplementation(() => {});

  render(<QuestionLessonDialog entryId={42} onClose={vi.fn()} />);

  const lessonDialog = await screen.findByRole("dialog", { name: "AI illustrated solution" });
  const openPrint = await within(lessonDialog).findByRole("button", {
    name: "Print illustrated solution",
  });
  fireEvent.click(openPrint);

  const previewDialog = await screen.findByRole("dialog", { name: "Print illustrated solution" });
  const preview = within(previewDialog);

  expect(preview.getByText("必修第一册 · 第三章 函数的概念与性质")).toBeInTheDocument();
  expect(preview.getByText("Factor the quadratic")).toBeInTheDocument();
  expect(preview.getByRole("img", { name: "Number line" })).toBeInTheDocument();
  expect(previewDialog.querySelector(".katex")).toBeInTheDocument();

  const figure = preview.getByRole("img", { name: "Question figure" });
  const printButton = preview.getByRole("button", { name: "Print / PDF" });
  expect(printButton).toBeDisabled();

  Object.defineProperties(figure, {
    complete: { value: true },
    naturalWidth: { value: 600 },
  });
  fireEvent.load(figure);
  await waitFor(() => expect(printButton).toBeEnabled());

  // Learner can toggle diagrams off and back on, and toggle the question header.
  const diagramsToggle = preview.getByRole("checkbox", { name: "Include diagrams" });
  fireEvent.click(diagramsToggle);
  expect(preview.queryByRole("img", { name: "Number line" })).not.toBeInTheDocument();
  fireEvent.click(diagramsToggle);
  expect(preview.getByRole("img", { name: "Number line" })).toBeInTheDocument();

  const questionToggle = preview.getByRole("checkbox", { name: "Include question" });
  fireEvent.click(questionToggle);
  expect(preview.queryByRole("img", { name: "Question figure" })).not.toBeInTheDocument();

  await waitFor(() => expect(printButton).toBeEnabled());
  fireEvent.click(printButton);
  expect(printed).toHaveBeenCalledOnce();

  fireEvent.click(preview.getByRole("button", { name: "Close" }));
  expect(await screen.findByRole("dialog", { name: "AI illustrated solution" })).toBeInTheDocument();
});
