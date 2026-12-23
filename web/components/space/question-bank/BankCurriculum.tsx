"use client";

import { useId, useState } from "react";
import { BookOpen, ChevronDown, ChevronRight, Settings2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { TextbookCatalog, TextbookSubject } from "@/lib/notebook-api";

type TextbookNode = {
  id: string;
  label: string;
  children?: TextbookNode[];
  selectable?: boolean;
};

function textbookSubjects(catalog: TextbookCatalog): TextbookSubject[] {
  return catalog.subjects ?? [{
    id: "math",
    title: "Mathematics",
    edition: catalog.edition,
    volumes: catalog.volumes,
    kb_ref: "北京高中数学教材",
  }];
}

export function findTextbookSection(catalog: TextbookCatalog | null, id: string) {
  if (!catalog || !id) return null;
  for (const subject of textbookSubjects(catalog)) {
    for (const volume of subject.volumes) {
      for (const chapter of volume.chapters) {
        const section = chapter.id === id ? chapter : chapter.sections.find(item => item.id === id);
        if (section) return { subject, label: `${volume.title} · ${section.number} ${section.title}` };
      }
    }
  }
  return null;
}

export function findTextbookNode(catalog: TextbookCatalog | null, id: string) {
  if (!catalog || !id || id === "unassigned") return null;
  for (const subject of textbookSubjects(catalog)) {
    if (subject.id === id) return { subject, label: subject.title };
    for (const volume of subject.volumes) {
      if (volume.id === id) return { subject, label: volume.title };
      for (const chapter of volume.chapters) {
        if (chapter.id === id) {
          return { subject, label: `${volume.title} · ${chapter.number} ${chapter.title}` };
        }
        const section = chapter.sections.find(item => item.id === id);
        if (section) {
          return { subject, label: `${volume.title} · ${section.number} ${section.title}` };
        }
      }
    }
  }
  return null;
}

function textbookNodes(
  catalog: TextbookCatalog,
  subjectLabel: (subject: string) => string,
  selectBranches: boolean,
): TextbookNode[] {
  return textbookSubjects(catalog).map(subject => ({
    id: subject.id,
    label: subject.custom
      ? `${subjectLabel(subject.title)} (${subjectLabel("Custom")})`
      : subjectLabel(subject.title),
    selectable: selectBranches,
    children: subject.volumes.map(volume => ({
      id: volume.id,
      label: volume.title,
      selectable: selectBranches,
      children: volume.chapters.map(chapter => ({
        id: chapter.id,
        label: `${chapter.number} ${chapter.title}`,
        children: chapter.sections.map(section => ({
          id: section.id,
          label: `${section.number} ${section.title}`,
        })),
      })),
    })),
  }));
}

function containsNode(nodes: TextbookNode[], id: string): boolean {
  return nodes.some(node => node.id === id || (node.children && containsNode(node.children, id)));
}

function CurriculumBranch({
  node,
  value,
  onChange,
}: {
  node: TextbookNode;
  value: string;
  onChange: (id: string) => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(
    () => value === node.id || containsNode(node.children ?? [], value),
  );
  const hasChildren = Boolean(node.children?.length);
  const expandOnly = node.selectable === false;
  const Arrow = open ? ChevronDown : ChevronRight;
  const active = value === node.id;
  const childrenId = useId();
  return (
    <li>
      <div className="flex items-center gap-1">
        {hasChildren && !expandOnly && (
          <button
            type="button"
            aria-expanded={open}
            aria-controls={open ? childrenId : undefined}
            aria-label={t("Expand or collapse {{title}}", { title: node.label })}
            className="grid h-7 w-7 shrink-0 place-items-center rounded text-muted-foreground hover:bg-muted"
            onClick={() => setOpen(value => !value)}
          >
            <Arrow size={14} aria-hidden="true" />
          </button>
        )}
        {!hasChildren && !expandOnly && <span className="w-7 shrink-0" />}
        <button
          type="button"
          onClick={() => {
            if (expandOnly) {
              setOpen(value => !value);
              return;
            }
            onChange(node.id);
            if (hasChildren) setOpen(true);
          }}
          aria-pressed={expandOnly ? undefined : active}
          aria-expanded={expandOnly ? open : undefined}
          aria-controls={expandOnly && open ? childrenId : undefined}
          className={`flex min-w-0 flex-1 items-start gap-2 rounded-md px-2 py-1.5 text-left text-[13px] leading-snug [overflow-wrap:anywhere] ${active ? "bg-primary/10 font-semibold text-primary" : "hover:bg-muted"}`}
        >
          {expandOnly && <Arrow size={14} className="mt-0.5 shrink-0 text-muted-foreground" aria-hidden="true" />}
          <span>{node.label}</span>
        </button>
      </div>
      {open && hasChildren && (
        <ul id={childrenId} className="ml-3.5 space-y-0.5 border-l border-border pl-1.5">
          {node.children?.map(child => (
            <CurriculumBranch key={child.id} node={child} value={value} onChange={onChange} />
          ))}
        </ul>
      )}
    </li>
  );
}

export function TextbookSectionPicker({
  catalog,
  value,
  onChange,
  disabled,
}: {
  catalog: TextbookCatalog | null;
  value: string;
  onChange: (id: string) => boolean | Promise<boolean>;
  disabled: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const pickerId = useId();
  const selection = findTextbookSection(catalog, value);
  const label = selection
    ? `${t(selection.subject.title)} · ${selection.label}`
    : value || t("Awaiting classification");

  if (!catalog) return value ? <p className="text-xs text-muted-foreground">{label}</p> : null;

  const nodes = open ? [
    { id: "", label: t("Awaiting classification") },
    ...textbookNodes(catalog, title => t(title), false),
  ] : [];
  return (
    <div>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={open ? pickerId : undefined}
        aria-label={`${t("Assign textbook section")} · ${label}`}
        disabled={disabled}
        onClick={() => setOpen(value => !value)}
        className="flex max-w-full items-start gap-1.5 rounded py-0.5 pr-1 text-left text-xs font-medium text-primary hover:underline disabled:opacity-60"
      >
        <BookOpen size={13} className="mt-px shrink-0" aria-hidden="true" />
        <span>{label}</span>
        <ChevronDown size={13} className={`mt-px shrink-0 ${open ? "rotate-180" : ""}`} aria-hidden="true" />
      </button>
      {open && (
        <fieldset
          id={pickerId}
          aria-label={t("Textbook section")}
          disabled={disabled}
          className="mt-1.5 max-w-md rounded-lg border border-border bg-card"
        >
          <ul className="max-h-72 space-y-0.5 overflow-y-auto p-2">
            {nodes.map(node => (
              <CurriculumBranch key={node.id} node={node} value={value} onChange={async id => {
                if (id === value || await onChange(id)) setOpen(false);
              }} />
            ))}
          </ul>
        </fieldset>
      )}
    </div>
  );
}

export default function BankCurriculum({
  catalog,
  value,
  onChange,
  onManage,
}: {
  catalog: TextbookCatalog;
  value: string;
  onChange: (id: string) => void;
  onManage?: () => void;
}) {
  const { t } = useTranslation();
  const nodes: TextbookNode[] = [
    { id: "", label: t("All questions") },
    { id: "unassigned", label: t("Awaiting classification") },
    ...textbookNodes(catalog, title => t(title), true),
  ];
  return (
    <nav
      aria-label={t("Textbook contents")}
      className="min-w-0 self-start rounded-xl border border-border bg-card"
    >
      <div className="flex items-center justify-between gap-2 border-b border-border px-3.5 py-3">
        <div className="flex items-center gap-2">
          <BookOpen size={16} className="text-primary" aria-hidden="true" />
          <h2 className="text-sm font-semibold">{t("Textbook contents")}</h2>
        </div>
        {onManage && (
          <button
            type="button"
            onClick={onManage}
            aria-label={t("Manage curriculum")}
            className="inline-flex items-center gap-1 rounded-md border border-border px-2 py-1 text-[11px] font-medium text-muted-foreground hover:bg-muted hover:text-foreground"
          >
            <Settings2 size={12} />
            {t("Manage curriculum")}
          </button>
        )}
      </div>
      <ul className="max-h-[42vh] space-y-0.5 overflow-y-auto p-2 lg:max-h-[65vh]">
        {nodes.map(node => (
          <CurriculumBranch key={node.id} node={node} value={value} onChange={onChange} />
        ))}
      </ul>
    </nav>
  );
}
