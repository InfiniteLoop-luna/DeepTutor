import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import SpaceLayout from "@/app/(shell)/(utility)/space/layout";
import SubjectFilesPage from "@/app/(shell)/(utility)/space/subject-files/page";
import SpaceWorkbenchesPage from "@/app/(shell)/(utility)/space/workbenches/page";
import { ensureLanguage, initI18n } from "@/i18n/init";

const router = vi.hoisted(() => ({ back: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  usePathname: () => window.location.pathname,
  useRouter: () => router,
}));
vi.mock("@/components/space/subject-files/SubjectFilesSection", () => ({
  SubjectFilesSection: () => <h1>Subject Files</h1>,
}));
vi.mock("@/components/space/WorkbenchesSection", () => ({
  default: () => <h1>Study Workbenches</h1>,
}));

beforeAll(async () => {
  const i18n = initI18n("zh");
  await ensureLanguage("zh");
  await i18n.changeLanguage("zh");
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe.each([
  { path: "/space/subject-files", Page: SubjectFilesPage },
  { path: "/space/workbenches", Page: SpaceWorkbenchesPage },
])("$path", ({ path, Page }) => {
  function clickBack(previous?: string, sameDocument = true) {
    window.history.replaceState(null, "", path + "?dt_workspace=school");
    if (previous) {
      vi.stubGlobal("navigation", {
        currentEntry: { index: 1 },
        entries: () => [{ url: new URL(previous, location.origin).href, sameDocument }],
      });
    }
    render(
      <SpaceLayout>
        <Page />
      </SpaceLayout>,
    );
    fireEvent.click(screen.getByRole("button", { name: "返回" }));
  }

  it("returns to the previous page with its existing history entry", () => {
    clickBack("/space/journal?dt_workspace=school&day=2");
    expect(router.back).toHaveBeenCalledOnce();
    expect(router.replace).not.toHaveBeenCalled();
  });

  it.each([
    [undefined, true],
    ["/login", true],
    [path, true],
    ["/space?dt_workspace=other", true],
    ["/chat", false],
  ] as const)("falls back to the current workspace from %s", (previous, sameDocument) => {
    clickBack(previous, sameDocument);
    expect(router.replace).toHaveBeenCalledWith("/space?dt_workspace=school");
    expect(router.back).not.toHaveBeenCalled();
  });
});
