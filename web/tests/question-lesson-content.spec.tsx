import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

vi.mock("@/components/common/MarkdownRenderer", () => ({
  default: ({ content, className }: { content: string; className?: string }) => (
    <div className={`md-renderer ${className ?? ""}`}>{content}</div>
  ),
}));

import { LessonVisual } from "@/components/video-lesson/QuestionLessonContent";
import type { LessonBeat } from "@/lib/question-lesson-api";

it("keeps flow diagram labels readable on the light diagram surface", () => {
  const beat: LessonBeat = {
    id: "step-1",
    markdown: "The condition is checked.",
    narration: "The condition is checked.",
    frames: 1,
    captions: [],
    recording: "",
    visual: {
      kind: "flow",
      nodes: ["Check the condition", "Apply the rule", "Read the result"],
    },
  };

  const { container } = render(<LessonVisual beat={beat} />);

  expect(screen.getByText("Check the condition")).toBeInTheDocument();
  expect(screen.getByText("Apply the rule")).toBeInTheDocument();
  expect(screen.getByText("Read the result")).toBeInTheDocument();

  const renderers = container.querySelectorAll(".md-renderer");
  expect(renderers).toHaveLength(3);
  renderers.forEach(renderer => {
    expect(renderer.className).toContain("[--foreground:#17233b]");
  });
});
