"use client";

import { useState } from "react";
import { Pencil } from "lucide-react";
import { useTranslation } from "react-i18next";
import MarkdownRenderer from "@/components/common/MarkdownRenderer";
import Modal from "@/components/common/Modal";
import Button from "@/components/ui/Button";
import { editedPdfMarkdown, practiceMarkdown } from "@/lib/practice-content";

/** Matches the backend cap on ``EntryUpdateRequest.question``. */
const MAX_STEM_LENGTH = 20000;

const field =
  "w-full rounded-lg border border-border bg-background px-2.5 py-2 text-sm text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary/60 disabled:opacity-70";

/**
 * Correct the stem of an existing bank entry.
 *
 * Mistakes are often imported from a photo or PDF, so the transcription can
 * carry OCR slips or stop mid-sentence. Only the question text changes: the
 * learner's answer, the diagnosis and the review schedule stay on the same
 * row, which is why this is an edit instead of a delete-and-re-add.
 */
export default function QuestionStemEditor({
  question,
  onClose,
  onSave,
}: {
  question: string;
  onClose: () => void;
  onSave: (question: string) => Promise<boolean>;
}) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState(question);
  const [saving, setSaving] = useState(false);
  const trimmed = draft.trim();
  const changed = trimmed !== question.trim();
  const empty = trimmed.length === 0;
  const canSave = !saving && changed && !empty;

  const save = async () => {
    if (!canSave) return;
    setSaving(true);
    try {
      // An imported page excerpt is kept as a reference figure once the
      // learner rewrites the transcription; that also lets the corrected text
      // render instead of the image-only view used for unresolved OCR.
      const ok = await onSave(editedPdfMarkdown(trimmed));
      if (ok) onClose();
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={t("Edit question stem")}
      titleIcon={<Pencil className="h-[18px] w-[18px]" />}
      width="xl"
      closeOnBackdrop={!saving}
      closeOnEscape={!saving}
      showCloseButton={!saving}
      footer={
        <div className="flex items-center justify-end gap-2">
          <Button variant="ghost" size="sm" onClick={onClose} disabled={saving}>
            {t("Cancel")}
          </Button>
          <Button
            variant="primary"
            size="sm"
            onClick={() => void save()}
            disabled={!canSave}
            loading={saving}
          >
            {t("Save changes")}
          </Button>
        </div>
      }
    >
      <div className="space-y-4 px-5 py-5">
        <p className="text-[12px] leading-relaxed text-[var(--muted-foreground)]">
          {t("Your original answer, diagnosis and review history stay unchanged.")}
        </p>
        <label className="block space-y-1 text-xs font-medium">
          <span>{t("Question")}</span>
          <textarea
            data-autofocus
            value={draft}
            rows={9}
            maxLength={MAX_STEM_LENGTH}
            onChange={event => setDraft(event.target.value)}
            aria-invalid={empty || undefined}
            aria-describedby={empty ? "question-stem-error" : undefined}
            className={field}
          />
        </label>
        {empty && (
          <p id="question-stem-error" role="alert" className="text-xs text-destructive">
            {t("Question stem cannot be empty.")}
          </p>
        )}
        <div>
          <p className="mb-1 text-xs font-medium text-[var(--muted-foreground)]">
            {t("Preview")}
          </p>
          <div className="min-h-[4rem] rounded-xl border border-[var(--border)] bg-[var(--muted)]/20 px-3 py-2.5">
            {empty ? (
              <p className="text-xs italic text-[var(--muted-foreground)]">—</p>
            ) : (
              <MarkdownRenderer
                learningTextSize={16}
                content={practiceMarkdown(editedPdfMarkdown(draft))}
                variant="prose"
                className="text-[14px] leading-relaxed [overflow-wrap:anywhere]"
                allowHtml={false}
                enableMath
              />
            )}
          </div>
        </div>
      </div>
    </Modal>
  );
}
