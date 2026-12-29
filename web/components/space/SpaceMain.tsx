"use client";

import Link from "next/link";
import { SkillLibraryScope } from "./SkillLibraryScope";
import { usePathname, useRouter } from "next/navigation";
import { ArrowLeft } from "lucide-react";
import { useTranslation } from "react-i18next";
import { FeaturePage, pageActionClass } from "@/components/layout/FeaturePage";
import { useUiLayoutLabel } from "@/features/ui-layout/tokens";
import { categoryForPath } from "@/lib/navigation";
import { activeWorkspaceId, scopedUrl, workspaceIdOf } from "@/lib/workspace-scope";

// Only retrace a navigation within this app and workspace. A new tab or an
// older browser without the Navigation API can always return to Space.
function canReturnToPreviousPage() {
  const { navigation } = window as Window & {
    navigation?: {
      currentEntry: NavigationHistoryEntry | null;
      entries(): NavigationHistoryEntry[];
    };
  };
  const index = navigation?.currentEntry?.index ?? 0;
  const previous = navigation?.entries()[index - 1];
  if (!previous?.sameDocument || !previous.url) return false;
  const url = new URL(previous.url);
  const workspace = workspaceIdOf(url.searchParams);
  return (
    url.pathname !== window.location.pathname &&
    url.pathname !== "/login" &&
    (workspace === null || workspace === activeWorkspaceId())
  );
}

function BackToPreviousPage() {
  const { t } = useTranslation();
  const router = useRouter();
  return (
    <button
      type="button"
      className={pageActionClass("secondary")}
      onClick={() => {
        if (canReturnToPreviousPage()) router.back();
        else router.replace(scopedUrl("/space"));
      }}
    >
      <ArrowLeft size={16} aria-hidden /> {t("Go back")}
    </button>
  );
}

// Hub-and-spoke: the dashboard at `/space` is the only navigator. Once inside a
// section we don't re-list every sibling on a rail — a single "back to the hub"
// link keeps the section focused and sends you to the overview to switch.
function BackToHub({ pathname }: { pathname: string }) {
  const { t } = useTranslation();
  const spaceLabel = useUiLayoutLabel("space");
  // Account-level sections hang off their own hub, not the workspace's.
  const personal = categoryForPath(pathname) === "personalization";
  return (
    <Link
      href={personal ? "/personalization" : "/space"}
      className="dt-section-back group inline-flex items-center gap-1.5 text-[13px] text-[var(--muted-foreground)] transition-colors hover:text-[var(--foreground)]"
    >
      <ArrowLeft
        size={15}
        strokeWidth={1.8}
        className="transition-transform group-hover:-translate-x-0.5"
      />
      {personal ? t("navigation.personalization") : spaceLabel}
    </Link>
  );
}

export default function SpaceMain({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  const pathname = usePathname() ?? "";
  const isDashboard = pathname === "/space";
  const showBackButton =
    pathname === "/space/subject-files" || pathname === "/space/workbenches";

  return (
    <FeaturePage>
      {!isDashboard && (
        <div className="mb-5">
          {showBackButton ? (
            <BackToPreviousPage />
          ) : (
            <BackToHub pathname={pathname} />
          )}
        </div>
      )}
      {['/space/skills', '/space/mcp'].includes(pathname) && (
        <div className="mb-5 rounded-lg border border-[var(--border)] p-3 text-sm text-[var(--muted-foreground)]">
          <ResourceLibraryNote />
        </div>
      )}
      {pathname === "/space/skills" && <SkillLibraryScope />}
      {children}
    </FeaturePage>
  );
}

function ResourceLibraryNote() {
  const { t } = useTranslation();
  return <>{t("Account resource library. Manage resources here and assign them to workspaces in Settings.")} <Link className="underline" href="/settings#workspace">{t("Workspaces")}</Link></>;
}
