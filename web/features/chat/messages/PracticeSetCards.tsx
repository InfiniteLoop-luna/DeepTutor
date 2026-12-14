import Link from "next/link";
import { ClipboardList, Play, Printer } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { StreamEvent } from "@/features/chat/model/protocol";
import { questionBankRoute } from "@/lib/learning-routes";

interface SavedSet {
  set_id: string;
  workspace_id: string;
  name: string;
  selected: number;
  requested: number;
}

function savedSets(events: StreamEvent[]) {
  const sets = new Map<string, SavedSet>();
  for (const event of events) {
    if (event.type !== "tool_result") continue;
    const metadata = event.metadata?.tool_metadata as
      | { question_bank?: Partial<SavedSet> & { action?: string } }
      | undefined;
    const row = metadata?.question_bank;
    if (row?.action !== "assemble_set") continue;
    const { set_id, workspace_id, name, selected, requested } = row;
    if (
      !set_id || typeof set_id !== "string" || typeof workspace_id !== "string" ||
      typeof name !== "string" || typeof selected !== "number" || typeof requested !== "number"
    ) continue;
    sets.set(set_id, { set_id, workspace_id, name, selected, requested });
  }
  return Array.from(sets.values());
}

/** Keep saved sets accessible on replay, even when the final answer omits the link. */
export function PracticeSetCards({ events }: { events: StreamEvent[] }) {
  const { t } = useTranslation();
  return savedSets(events).map(set => {
    function href(action?: "practice" | "print") {
      const query = new URLSearchParams({
        view: "sets",
        set: set.set_id,
        dt_workspace: set.workspace_id,
      });
      if (action) query.set("action", action);
      return questionBankRoute(query, set.workspace_id);
    }
    return (
      <div
        key={set.set_id}
        className="mt-3 flex flex-wrap items-center gap-3 rounded-xl border border-border bg-card p-3 text-sm"
      >
        <ClipboardList size={18} className="text-primary" aria-hidden />
        <div className="min-w-0 flex-1 basis-40">
          <Link href={href()} className="break-words font-medium hover:underline">
            {set.name}
          </Link>
          <p className="mt-0.5 text-xs text-muted-foreground">
            {t("paper.count", { total: `${set.selected}/${set.requested}` })}
          </p>
        </div>
        <Link
          href={href("practice")}
          className="inline-flex items-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-primary-foreground"
        >
          <Play size={14} aria-hidden />
          {t("Start practice set")}
        </Link>
        <Link
          href={href("print")}
          className="inline-flex items-center gap-1.5 rounded-lg border border-border px-3 py-1.5 hover:bg-muted"
        >
          <Printer size={14} aria-hidden />
          {t("Print questions")}
        </Link>
      </div>
    );
  });
}
