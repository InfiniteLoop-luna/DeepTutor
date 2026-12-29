"use client";

import { useEffect, useState } from "react";
import dynamic from "next/dynamic";
import { useRouter } from "next/navigation";
import { useTranslation } from "react-i18next";
import { AlertTriangle, ClipboardList, GraduationCap, Inbox, Loader2, Search, Sparkles } from "lucide-react";
import SpaceSectionHeader from "@/components/space/SpaceSectionHeader";
import { masterySessionsRoute } from "@/lib/learning-routes";
import type { NotebookEntry } from "@/lib/notebook-api";
import { notify } from "@/lib/notifications";
import { setPendingPrompt } from "@/lib/pending-prompt";
import { launchPracticeMasteryHandoff } from "@/lib/practice-api";
import BankCurriculum, { findTextbookNode } from "./BankCurriculum";
import BankExport from "./BankExport";
import BankSelectionBar from "./BankSelectionBar";
import BankToolbar from "./BankToolbar";
import CategoryManager from "./CategoryManager";
import CurriculumManagerDialog from "./CurriculumManagerDialog";
import QuestionCard from "./QuestionCard";
import { SavePracticeSet } from "./PracticeSets";
import { DEFAULT_SCOPE, useQuestionBank } from "./useQuestionBank";

const QuestionLessonDialog = dynamic(
  () => import("@/components/video-lesson/QuestionLessonDialog"),
  { ssr: false },
);
const QuestionPrintPreview = dynamic(() => import("./QuestionPrintPreview"), {
  ssr: false,
});

function EmptyState({
  icon: Icon,
  title,
  hint,
}: {
  icon: typeof ClipboardList;
  title: string;
  hint: string;
}) {
  return (
    <div className="flex min-h-[300px] flex-col items-center justify-center rounded-xl border border-dashed border-[var(--border)] text-center">
      <div className="mb-3 rounded-xl bg-[var(--muted)] p-2.5 text-[var(--muted-foreground)]">
        <Icon size={18} />
      </div>
      <p className="text-[14px] font-medium text-[var(--foreground)]">{title}</p>
      <p className="mt-1.5 max-w-xs text-[13px] text-[var(--muted-foreground)]">{hint}</p>
    </div>
  );
}

export default function QuestionBankSection({
  embedded = false,
  mistakesOnly = false,
  onPractice,
  onChanged,
  pdfSourceId,
  onClearPdfSource,
}: {
  embedded?: boolean;
  mistakesOnly?: boolean;
  onPractice?: (ids: number[]) => void;
  onChanged?: () => void;
  pdfSourceId?: string;
  onClearPdfSource?: () => void;
}) {
  const { t } = useTranslation();
  const router = useRouter();
  const bank = useQuestionBank({ mistakesOnly, pdfSourceId });
  useEffect(() => {
    onChanged?.();
  }, [bank.stats, onChanged]);
  const [managerOpen, setManagerOpen] = useState(false);
  const [curriculumManagerOpen, setCurriculumManagerOpen] = useState(false);
  const [masteryLaunching, setMasteryLaunching] = useState(false);
  const [pasteOpen, setPasteOpen] = useState(false);
  const [printEntries, setPrintEntries] = useState<NotebookEntry[] | null>(null);

  const selectedEntries = bank.items.filter(item => bank.selectedIds.has(item.id));
  const selectedIds = selectedEntries.map(item => item.id);
  const pageSelected = selectedIds.length > 0 && selectedIds.length === bank.items.length;
  const searching = bank.searchInput.trim().length > 0;
  const familyView = Boolean(bank.reviewFilters.familyRootId);
  const similarView = Boolean(bank.reviewFilters.similarToId);
  const curriculumSidebar = familyView || similarView ? null : bank.curriculum;
  const activeTextbookNodeId = bank.reviewFilters.textbookNode ?? "";
  const activeTextbookNode = findTextbookNode(bank.curriculum, activeTextbookNodeId);

  const handleLaunchMastery = async () => {
    if (!activeTextbookNode || masteryLaunching) return;
    setMasteryLaunching(true);
    try {
      const handoff = await launchPracticeMasteryHandoff({
        node_id: activeTextbookNodeId,
        entry_ids: selectedIds.length ? selectedIds : undefined,
      });
      if (handoff.opening_message) {
        setPendingPrompt(handoff.opening_message, "mastery_path");
      }
      router.push(masterySessionsRoute(handoff.path_id));
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), { tone: "error" });
    } finally {
      setMasteryLaunching(false);
    }
  };

  return (
    <div className="space-y-3">
      {printEntries && (
        <QuestionPrintPreview
          entries={printEntries}
          onSaved={() => void bank.refresh()}
          onClose={() => setPrintEntries(null)}
        />
      )}
      {curriculumManagerOpen && bank.curriculum && (
        <CurriculumManagerDialog
          catalog={bank.curriculum}
          onClose={() => setCurriculumManagerOpen(false)}
          onSaved={async selectedNodeId => {
            await bank.reloadCurriculum();
            if (selectedNodeId !== undefined) {
              bank.setReviewFilters({ ...bank.reviewFilters, textbookNode: selectedNodeId });
            }
            await bank.refresh();
          }}
        />
      )}
      {!embedded && (
        <SpaceSectionHeader
          title={t("Question Bank")}
          description={t(
            "Review and organize quiz questions across sessions. Bookmark items, group them into categories, and jump back to the original chat.",
          )}
          meta={
            <>
              <span className="rounded-full border border-[var(--border)] bg-[var(--card)] px-2 py-0.5 text-[10.5px] font-medium text-[var(--muted-foreground)]">
                {bank.stats.total} {t("questions.count.suffix")}
              </span>
            </>
          }
        />
      )}

      {mistakesOnly && (
        <p className="text-sm text-muted-foreground">
          {t("Mistakes stay here after review. Mark a question resolved to pause its daily reviews.")}
        </p>
      )}

      <div className={`grid gap-4 ${curriculumSidebar ? "lg:grid-cols-[270px_minmax(0,1fr)]" : ""}`}>
        {curriculumSidebar && (
          <BankCurriculum
            catalog={curriculumSidebar}
            value={bank.reviewFilters.textbookNode ?? ""}
            onChange={textbookNode =>
              bank.setReviewFilters({ ...bank.reviewFilters, textbookNode })
            }
            onManage={() => setCurriculumManagerOpen(true)}
          />
        )}
        <div className="min-w-0 space-y-3">
          <div className="flex min-h-9 flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-3">
              <p className="text-sm font-medium text-foreground" aria-live="polite">
                {bank.loading
                  ? t("Loading…")
                  : t("{{count}} matching questions", { count: bank.total })}
              </p>
              <BankExport bank={bank} mistakesOnly={mistakesOnly} />
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {activeTextbookNode && (
                <button
                  type="button"
                  disabled={masteryLaunching}
                  onClick={() => void handleLaunchMastery()}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-sm font-medium text-emerald-700 hover:bg-emerald-500/15 disabled:opacity-40 dark:text-emerald-300"
                >
                  {masteryLaunching ? (
                    <Loader2 size={15} className="animate-spin" />
                  ) : (
                    <GraduationCap size={15} />
                  )}
                  {mistakesOnly
                    ? t("Study mistakes in Mastery Path")
                    : t("Study in Mastery Path")}
                </button>
              )}
              {!mistakesOnly && !pdfSourceId && (
                <button
                  type="button"
                  onClick={() => setPasteOpen(true)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-primary/25 bg-primary/5 px-3 py-2 text-sm font-medium text-primary hover:bg-primary/10"
                >
                  <Sparkles size={15} />
                  {t("Paste a question to solve")}
                </button>
              )}
              {onPractice && (
                <>
                  <SavePracticeSet ids={selectedIds} onSaved={bank.clearSelection} />
                  <button
                    type="button"
                    disabled={bank.loading || bank.refreshing || !bank.items.length}
                    onClick={() =>
                      onPractice(selectedIds.length ? selectedIds : bank.items.map(item => item.id))
                    }
                    className="rounded-lg bg-primary px-3 py-2 text-sm font-medium text-primary-foreground disabled:opacity-40"
                  >
                    {selectedIds.length
                      ? t("Practice selected ({{count}})", { count: selectedIds.length })
                      : t("Practice this page")}
                  </button>
                </>
              )}
            </div>
          </div>
          {pasteOpen && (
            <QuestionLessonDialog
              onClose={() => setPasteOpen(false)}
              onQuestionSaved={() => void bank.refresh()}
            />
          )}

          <BankToolbar
            search={bank.searchInput}
            sort={bank.sort}
            refreshing={bank.refreshing}
            managerOpen={managerOpen}
            filters={bank.reviewFilters}
            materials={bank.materials}
            categories={bank.categories}
            scope={bank.scope}
            mistakesOnly={mistakesOnly}
            onSearchChange={bank.setSearchInput}
            onSortChange={bank.setSort}
            onFiltersChange={bank.setReviewFilters}
            onToggleManager={() => setManagerOpen(open => !open)}
            onScopeChange={bank.setScope}
            onClearPdfSource={onClearPdfSource}
          />

          {managerOpen && !familyView && !similarView && (
            <CategoryManager
              categories={bank.categories}
              onCreate={bank.addCategory}
              onRename={bank.renameExistingCategory}
              onDelete={bank.removeCategory}
            />
          )}

          {bank.loading ? (
            <div className="flex min-h-[300px] items-center justify-center">
              <Loader2 className="h-5 w-5 animate-spin text-[var(--muted-foreground)]" />
            </div>
          ) : bank.error ? (
            <div className="flex min-h-[300px] flex-col items-center justify-center rounded-xl border border-dashed border-red-300 text-center dark:border-red-900">
              <div className="mb-3 rounded-xl bg-red-50 p-2.5 text-red-500 dark:bg-red-950/30">
                <AlertTriangle size={18} />
              </div>
              <p className="text-[14px] font-medium text-[var(--foreground)]">
                {t("Failed to load entries")}
              </p>
              <p className="mt-1.5 max-w-xs text-[13px] text-[var(--muted-foreground)]">
                {bank.error}
              </p>
              <button
                type="button"
                onClick={() => void bank.refresh()}
                className="mt-3 rounded-lg bg-[var(--primary)] px-4 py-1.5 text-[12px] font-medium text-white"
              >
                {t("Retry")}
              </button>
            </div>
          ) : bank.items.length === 0 ? (
            similarView ? (
              <EmptyState
                icon={Search}
                title={t("No similar questions in bank")}
                hint={t("Generate AI variants or import more questions to build related practice.")}
              />
            ) : searching ? (
              <EmptyState
                icon={Search}
                title={t("No matching questions")}
                hint={t("Try a different word, or clear the search to see everything.")}
              />
            ) : bank.scope.kind === "uncategorized" ? (
              <EmptyState
                icon={Inbox}
                title={t("Everything is filed")}
                hint={t("No questions are waiting to be sorted into a category.")}
              />
            ) : bank.stats.total === 0 ? (
              <EmptyState
                icon={ClipboardList}
                title={t("No entries yet")}
                hint={t("Questions from your quizzes will appear here.")}
              />
            ) : (
              <EmptyState
                icon={ClipboardList}
                title={t("Nothing in this view")}
                hint={t("Switch to another filter to see your other questions.")}
              />
            )
          ) : (
            <>
              <div className="flex min-h-11 flex-wrap items-center justify-between gap-x-3 rounded-xl border border-primary/25 bg-primary/5 px-4">
                <label className="inline-flex min-h-11 cursor-pointer select-none items-center gap-3 text-sm font-semibold text-foreground has-[:disabled]:cursor-wait has-[:disabled]:opacity-60">
                  <input
                    type="checkbox"
                    ref={input => {
                      if (input) input.indeterminate = selectedIds.length > 0 && !pageSelected;
                    }}
                    checked={pageSelected}
                    disabled={bank.refreshing}
                    onChange={pageSelected ? bank.clearSelection : bank.selectAll}
                    className="size-5 cursor-pointer accent-[var(--primary)] disabled:cursor-wait"
                  />
                  {t("Select all on this page")}
                </label>
                <span aria-live="polite" className="py-1 text-sm tabular-nums text-muted-foreground">
                  {t("{{selected}} of {{total}} selected", {
                    selected: selectedIds.length,
                    total: bank.items.length,
                  })}
                </span>
              </div>
              <ul
                className={`flex flex-col gap-2.5 transition-opacity ${
                  bank.refreshing ? "opacity-60" : ""
                }`}
              >
                {bank.items.map(entry => (
                  <QuestionCard
                    key={entry.id}
                    entry={entry}
                    mistakesOnly={mistakesOnly && !familyView && !similarView}
                    listQuery={bank.listQuery}
                    collapseAnswers={embedded}
                    categories={bank.categories}
                    selected={bank.selectedIds.has(entry.id)}
                    disabled={bank.pendingIds.has(entry.id)}
                    onToggleSelected={() => bank.toggleSelected(entry.id)}
                    onToggleBookmark={() => void bank.toggleBookmark(entry)}
                    onToggleResolved={() => void bank.toggleResolved(entry)}
                    onDelete={() => {
                      if (window.confirm(t("Delete this entry?"))) void bank.removeEntry(entry);
                    }}
                    onFile={categoryId => bank.fileEntries([entry.id], categoryId)}
                    onUnfile={categoryId => bank.unfileEntries([entry.id], categoryId)}
                    onCreateAndFile={name => bank.fileIntoNewCategory([entry.id], name)}
                    onSaveQuestionStem={question => bank.updateStem(entry.id, question)}
                    onSaveEntryPatch={updates => bank.updateEntryFields(entry.id, updates)}
                    onVariantsSaved={() => void bank.refresh()}
                    onPracticeVariants={onPractice}
                    onViewFamily={rootId =>
                      bank.setReviewFilters({
                        ...bank.reviewFilters,
                        similarToId: undefined,
                        familyRootId: rootId,
                      })
                    }
                    onFindSimilar={entryId =>
                      bank.setReviewFilters({
                        ...bank.reviewFilters,
                        familyRootId: undefined,
                        similarToId: entryId,
                      })
                    }
                    curriculum={bank.curriculum}
                    onAssignTextbook={id => bank.assignTextbookSection(entry.id, id)}
                  />
                ))}
              </ul>

              {(bank.total > 60 || bank.page > 0) && (
                <nav
                  aria-label={t("Question pages")}
                  className="flex items-center justify-center gap-4 py-3 text-sm"
                >
                  <button
                    type="button"
                    disabled={bank.page === 0 || bank.refreshing}
                    onClick={() => bank.setPage(bank.page - 1)}
                    className="rounded-lg border border-[var(--border)] px-3 py-2 disabled:opacity-40"
                  >
                    {t("Previous page")}
                  </button>
                  <span className="text-[var(--muted-foreground)]">
                    {t("Page {{page}} of {{pages}}", {
                      page: bank.page + 1,
                      pages: Math.max(1, Math.ceil(bank.total / 60)),
                    })}
                  </span>
                  <button
                    type="button"
                    disabled={(bank.page + 1) * 60 >= bank.total || bank.refreshing}
                    onClick={() => bank.setPage(bank.page + 1)}
                    className="rounded-lg border border-[var(--border)] px-3 py-2 disabled:opacity-40"
                  >
                    {t("Next page")}
                  </button>
                </nav>
              )}

              <BankSelectionBar
                count={selectedIds.length}
                visibleCount={bank.items.length}
                scope={familyView ? DEFAULT_SCOPE : bank.scope}
                categories={bank.categories}
                onSelectAll={bank.selectAll}
                onClear={bank.clearSelection}
                onPrint={() => {
                  if (selectedEntries.length > 0) setPrintEntries(selectedEntries);
                }}
                // Clear the selection only when the write landed — a failed
                // bulk action should leave the rows staged for a retry.
                onFile={async categoryId => {
                  const ok = await bank.fileEntries(selectedIds, categoryId);
                  if (ok) bank.clearSelection();
                  return ok;
                }}
                onCreateAndFile={async name => {
                  const ok = await bank.fileIntoNewCategory(selectedIds, name);
                  if (ok) bank.clearSelection();
                  return ok;
                }}
                onUnfileFromCurrent={async () => {
                  if (bank.scope.kind !== "category") return false;
                  const ok = await bank.unfileEntries(selectedIds, bank.scope.categoryId);
                  if (ok) bank.clearSelection();
                  return ok;
                }}
              />
            </>
          )}
        </div>
      </div>
    </div>
  );
}
