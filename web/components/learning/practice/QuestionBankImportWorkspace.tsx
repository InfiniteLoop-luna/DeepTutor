"use client";

import { useState } from "react";
import { useTranslation } from "react-i18next";
import QuestionBankPdfImport from "@/components/space/question-bank/QuestionBankPdfImport";
import type { ImportTarget } from "@/lib/question-bank-pdf-api";
import { PracticeImport } from "./PracticeImport";

export function QuestionBankImportWorkspace({
  onImported,
  onBrowseSource,
  onClose,
  initialTarget = "bank",
}: {
  onImported: (message?: string) => void;
  onBrowseSource?: (id: string) => void;
  onClose?: () => void;
  initialTarget?: ImportTarget;
}) {
  const { t } = useTranslation();
  const [structured, setStructured] = useState(false);
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        {([false, true] as const).map(value => (
          <button
            type="button"
            key={String(value)}
            aria-pressed={value === structured}
            onClick={() => setStructured(value)}
            className={`rounded-lg border px-3 py-1.5 text-sm ${value === structured ? "border-primary/30 bg-primary/10 font-medium text-primary" : "border-border hover:bg-muted"}`}
          >
            {t(value ? "Spreadsheet or JSON" : "PDF and photo sources")}
          </button>
        ))}
      </div>
      <div hidden={structured}>
        <QuestionBankPdfImport active={!structured} initialTarget={initialTarget} onClose={onClose} onImported={() => onImported()} onBrowseSource={onBrowseSource} />
      </div>
      {structured && (
        <PracticeImport
          initialTarget={initialTarget}
          onClose={onClose ?? (() => setStructured(false))}
          onImported={onImported}
        />
      )}
    </div>
  );
}
