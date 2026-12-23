import type {
  TextbookCatalog,
  TextbookChapter,
  TextbookSection,
  TextbookSubject,
  TextbookVolume,
} from "@/lib/notebook-api";

export interface TextbookIndexSection {
  subject: TextbookSubject;
  volume: TextbookVolume;
  chapter: TextbookChapter;
  section: TextbookSection;
}

/** Curriculum subjects, falling back to the legacy top-level math volumes. */
export function textbookSubjects(catalog: TextbookCatalog | null): TextbookSubject[] {
  if (!catalog) return [];
  if (catalog.subjects?.length) return catalog.subjects;
  if (!catalog.volumes.length) return [];
  return [
    {
      id: "math",
      title: "Mathematics",
      edition: catalog.edition || "Mathematics",
      volumes: catalog.volumes,
      kb_ref: "",
    },
  ];
}

/** All textbook sections filed under a subject, in textbook order. */
export function textbookSectionsForSubject(
  catalog: TextbookCatalog | null,
  subjectId: string,
): TextbookIndexSection[] {
  if (!catalog || !subjectId) return [];
  const sections: TextbookIndexSection[] = [];
  for (const subject of textbookSubjects(catalog)) {
    if (subject.id !== subjectId) continue;
    for (const volume of subject.volumes) {
      for (const chapter of volume.chapters) {
        for (const section of chapter.sections) {
          sections.push({ subject, volume, chapter, section });
        }
      }
    }
  }
  return sections;
}

/** Human-readable locator for a subject, volume, chapter, or section ID. */
export function textbookReferenceLabel(
  catalog: TextbookCatalog | null,
  referenceId: string,
): string {
  if (!catalog || !referenceId) return "";
  for (const subject of textbookSubjects(catalog)) {
    if (subject.id === referenceId) return subject.title;
    for (const volume of subject.volumes) {
      if (volume.id === referenceId) return volume.title;
      for (const chapter of volume.chapters) {
        if (chapter.id === referenceId) {
          return `${volume.title} · ${chapter.number} ${chapter.title}`;
        }
        for (const section of chapter.sections) {
          if (section.id === referenceId) {
            return `${volume.title} · ${chapter.number} ${chapter.title} · ${section.number} ${section.title}`;
          }
        }
      }
    }
  }
  return "";
}
