import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { SubjectFilesSection } from "@/components/space/subject-files/SubjectFilesSection";
import type { SchemaLibraryFile as LibraryFile } from "@/contracts/generated/api";
import { initI18n } from "@/i18n/init";
import * as fileLibraryApi from "@/lib/file-library-api";
import * as notebookApi from "@/lib/notebook-api";

vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams("dt_workspace=ws-test"),
}));

vi.mock("@/lib/file-library-api", () => ({
  listSubjectFiles: vi.fn(),
  uploadSubjectFile: vi.fn(),
  updateSubjectFile: vi.fn(),
  deleteSubjectFile: vi.fn(),
  restoreSubjectFile: vi.fn(),
  downloadSubjectFileUrl: vi.fn(() => "/download"),
}));

vi.mock("@/lib/notebook-api", () => ({
  getTextbookCatalog: vi.fn(),
}));

vi.mock("@/lib/notifications", () => ({
  notify: vi.fn(),
}));

initI18n("en");

const textbookCatalog: notebookApi.TextbookCatalog = {
  edition: "人教A版 · 高中数学",
  volumes: [],
  subjects: [
    {
      id: "math",
      title: "Mathematics",
      edition: "人教A版 · 高中数学",
      kb_ref: "北京高中数学教材",
      volumes: [
        {
          id: "b1",
          title: "必修第一册",
          chapters: [
            {
              id: "b1-1",
              number: "1",
              title: "集合与常用逻辑用语",
              sections: [
                { id: "b1-1.1", number: "1.1", title: "集合的概念" },
                { id: "b1-1.2", number: "1.2", title: "集合间的基本关系" },
              ],
            },
          ],
        },
      ],
    },
  ],
};

const fileEntry: LibraryFile = {
  id: "f1",
  sha256: "a".repeat(64),
  subject: "math",
  textbook_section_id: "b1-1.2",
  filename: "导数讲义.pdf",
  mime_type: "application/pdf",
  size_bytes: 2048,
  library_path: "f1.pdf",
  created_at: 1_700_000_000,
  updated_at: 1_700_000_000,
  is_deleted: false,
  deleted_at: null,
};

function mockApi() {
  vi.mocked(fileLibraryApi.listSubjectFiles).mockResolvedValue({
    files: [fileEntry],
    subjects: [
      { id: "unclassified", zh: "未分类", en: "Unclassified", count: 0 },
      { id: "math", zh: "数学", en: "Mathematics", count: 1 },
      { id: "physics", zh: "物理", en: "Physics", count: 0 },
    ],
    total: 1,
    matches: 1,
    offset: 0,
    max_upload_bytes: 10_000_000,
  });
  vi.mocked(notebookApi.getTextbookCatalog).mockResolvedValue(textbookCatalog);
  vi.mocked(fileLibraryApi.uploadSubjectFile).mockResolvedValue({
    ...fileEntry,
    id: "f2",
    filename: "handout.pdf",
    textbook_section_id: "b1-1.1",
  });
  vi.mocked(fileLibraryApi.updateSubjectFile).mockResolvedValue(fileEntry);
}

beforeEach(() => {
  vi.clearAllMocks();
  mockApi();
});

it("shows a file's textbook index and uploads with the chosen subject and index", async () => {
  render(<SubjectFilesSection />);

  expect(await screen.findByText("导数讲义.pdf")).toBeInTheDocument();
  expect(
    screen.getByText("必修第一册 · 1 集合与常用逻辑用语 · 1.2 集合间的基本关系"),
  ).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /Upload files/ }));
  const dialog = await screen.findByRole("dialog");
  const subjectSelect = within(dialog).getByLabelText("Subject");
  const indexSelect = within(dialog).getByLabelText("Textbook index");
  expect(indexSelect).toHaveValue("");

  fireEvent.change(subjectSelect, { target: { value: "math" } });
  expect(
    within(dialog).getByText("Bind files to a textbook section under this subject."),
  ).toBeInTheDocument();

  fireEvent.change(indexSelect, { target: { value: "b1-1.1" } });
  expect(indexSelect).toHaveValue("b1-1.1");

  const input = dialog.querySelector<HTMLInputElement>('input[type="file"]');
  expect(input).not.toBeNull();
  const file = new File(["handout"], "handout.pdf", { type: "application/pdf" });
  fireEvent.change(input as HTMLInputElement, { target: { files: [file] } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Upload" }));

  await waitFor(() =>
    expect(fileLibraryApi.uploadSubjectFile).toHaveBeenCalledWith(
      file,
      "math",
      "ws-test",
      "b1-1.1",
    ),
  );
});

it("clears the textbook index when the subject changes and updates an edited file", async () => {
  render(<SubjectFilesSection />);

  fireEvent.click(await screen.findByRole("button", { name: "Edit 导数讲义.pdf" }));
  const dialog = await screen.findByRole("dialog");
  const subjectSelect = within(dialog).getByLabelText("Subject");
  const indexSelect = within(dialog).getByLabelText("Textbook index");
  expect(indexSelect).toHaveValue("b1-1.2");

  fireEvent.change(subjectSelect, { target: { value: "physics" } });
  expect(indexSelect).toHaveValue("");
  expect(
    within(dialog).getByText("No textbook index is available for this subject yet."),
  ).toBeInTheDocument();

  fireEvent.change(subjectSelect, { target: { value: "math" } });
  fireEvent.change(indexSelect, { target: { value: "b1-1.1" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Save changes" }));

  await waitFor(() =>
    expect(fileLibraryApi.updateSubjectFile).toHaveBeenCalledWith(
      "f1",
      {
        filename: undefined,
        subject: undefined,
        textbook_section_id: "b1-1.1",
      },
      "ws-test",
    ),
  );
});

it("allows clearing an existing textbook index", async () => {
  render(<SubjectFilesSection />);

  fireEvent.click(await screen.findByRole("button", { name: "Edit 导数讲义.pdf" }));
  const dialog = await screen.findByRole("dialog");
  const indexSelect = within(dialog).getByLabelText("Textbook index");
  expect(indexSelect).toHaveValue("b1-1.2");

  fireEvent.change(indexSelect, { target: { value: "" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Save changes" }));

  await waitFor(() =>
    expect(fileLibraryApi.updateSubjectFile).toHaveBeenCalledWith(
      "f1",
      {
        filename: undefined,
        subject: undefined,
        textbook_section_id: "",
      },
      "ws-test",
    ),
  );
});
