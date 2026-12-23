"use client";

import { ChevronRight, ExternalLink, Sparkles } from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  workbenchTextbookPdfUrl,
  type WorkbenchTextbook,
  type WorkbenchTextbookWorkbench,
  type WorkbenchTextbookTopic,
} from "@/lib/workbenches-api";

const BRANCH_ROW = "flex cursor-pointer list-none items-start gap-1.5 rounded-md px-1.5 py-1.5 text-xs leading-snug hover:bg-[var(--muted)]/60 focus-visible:outline focus-visible:outline-[var(--primary)] [&::-webkit-details-marker]:hidden";
const NESTED_LIST = "ml-2.5 space-y-0.5 border-l border-[var(--border)] pl-1.5";

export function WorkbenchTextbookTree({
  catalogs,
  selectedSectionId,
  onSelect,
  workbenchesBySection,
  onOpenWorkbench,
}: {
  catalogs: WorkbenchTextbook[];
  selectedSectionId: string;
  onSelect: (sectionId: string) => void;
  workbenchesBySection?: Map<string, WorkbenchTextbookWorkbench[]>;
  onOpenWorkbench?: (workbench: WorkbenchTextbookWorkbench) => void;
}) {
  const { t } = useTranslation();
  return (
    <ul id="workbench-textbook-tree" aria-label={t("Textbook contents")} className="space-y-0.5">
      {catalogs.flatMap((catalog) => catalog.volumes.map((volume) => (
        <li key={`${catalog.kb_ref}:${volume.id}`}>
          <details className="group/volume">
            <summary className={`${BRANCH_ROW} font-medium text-[var(--foreground)]`}>
              <ChevronRight size={12} aria-hidden="true" className="mt-0.5 shrink-0 text-[var(--muted-foreground)] transition-transform group-open/volume:rotate-90" />
              <span>{catalogs.length > 1 ? `${catalog.edition} · ${volume.title}` : volume.title}</span>
            </summary>
            <ul className={NESTED_LIST}>
              {volume.chapters.map((chapter) => (
                <li key={chapter.number}>
                  <details className="group/chapter">
                    <summary className={`${BRANCH_ROW} text-[var(--foreground)]`}>
                      <ChevronRight size={12} aria-hidden="true" className="mt-0.5 shrink-0 text-[var(--muted-foreground)] transition-transform group-open/chapter:rotate-90" />
                      <span>{chapter.number}. {chapter.title}</span>
                    </summary>
                    <ul className={NESTED_LIST}>
                      {chapter.sections.map((section) => {
                        const active = section.id === selectedSectionId;
                        const linked = workbenchesBySection?.get(section.id) ?? [];
                        return (
                          <li key={section.id}>
                            <button
                              type="button"
                              aria-current={active ? "true" : undefined}
                              onClick={() => onSelect(section.id)}
                              className={`w-full rounded-md px-2 py-1.5 text-left text-xs leading-snug focus-visible:outline focus-visible:outline-[var(--primary)] ${active
                                ? "bg-[var(--primary)]/10 font-semibold text-[var(--primary)]"
                                : "text-[var(--muted-foreground)] hover:bg-[var(--muted)]/60 hover:text-[var(--foreground)]"}`}
                            >
                              {section.number} {section.title}
                              {linked.length > 0 && (
                                <span className="ml-1 tabular-nums opacity-75">
                                  ({linked.length})
                                </span>
                              )}
                            </button>
                            {linked.length > 0 && (
                              <ul className={NESTED_LIST}>
                                {linked.map((workbench) => (
                                  <li key={workbench.id}>
                                    <button
                                      type="button"
                                      onClick={() => onOpenWorkbench?.(workbench)}
                                      className="w-full rounded-md px-2 py-1 text-left text-[11px] leading-snug text-[var(--muted-foreground)] hover:bg-[var(--muted)]/60 hover:text-[var(--foreground)] focus-visible:outline focus-visible:outline-[var(--primary)]"
                                    >
                                      {workbench.starred ? "★ " : ""}
                                      {workbench.title}
                                    </button>
                                  </li>
                                ))}
                              </ul>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  </details>
                </li>
              ))}
            </ul>
          </details>
        </li>
      )))}
    </ul>
  );
}

export function WorkbenchTextbookDetails({
  topic,
  subjectLabel,
  onGenerate,
}: {
  topic: WorkbenchTextbookTopic;
  subjectLabel: string;
  onGenerate: () => void;
}) {
  const { t } = useTranslation();
  const { catalog, volume, chapter, section } = topic;
  const pages = section.printed_page === section.printed_end_page
    ? String(section.printed_page)
    : `${section.printed_page}–${section.printed_end_page}`;

  return (
    <section
      aria-labelledby="workbench-textbook-section-title"
      className="flex flex-wrap items-end justify-between gap-3 rounded-xl border border-[var(--border)] bg-[var(--card)] px-4 py-3.5"
    >
      <div className="min-w-0 space-y-1">
        <p className="text-xs text-[var(--muted-foreground)]">
          {catalog.edition} · {subjectLabel} · {volume.title} · {chapter.title}
        </p>
        <h2 id="workbench-textbook-section-title" className="text-base font-semibold leading-snug">{section.title}</h2>
        <p className="text-xs text-[var(--muted-foreground)]">{t("Textbook pages {{pages}}", { pages })}</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <a
          href={workbenchTextbookPdfUrl(topic)}
          target="_blank"
          rel="noreferrer"
          className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[var(--border)] px-2.5 text-xs hover:bg-[var(--muted)]"
        >
          <ExternalLink size={12} aria-hidden="true" /> {t("Open textbook PDF")}
        </a>
        <button
          type="button"
          onClick={onGenerate}
          className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-[var(--primary)] px-2.5 text-xs font-medium text-[var(--primary-foreground)] hover:opacity-90"
        >
          <Sparkles size={13} aria-hidden="true" /> {t("Generate from textbook")}
        </button>
      </div>
    </section>
  );
}
