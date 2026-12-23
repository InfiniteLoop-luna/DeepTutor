"use client";

import { useEffect, useState } from "react";
import { Check, Plus } from "lucide-react";
import { useTranslation } from "react-i18next";
import { listNotebookEntries, type NotebookEntryListResponse } from "@/lib/notebook-api";

const PAGE_SIZE = 10;

export default function PracticeSetBankSearch({
  selectedIds,
  onAdd,
}: {
  selectedIds: Set<number>;
  onAdd: (id: number, question: string, points: number) => void;
}) {
  const { t } = useTranslation();
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [retry, setRetry] = useState(0);
  const [page, setPage] = useState<NotebookEntryListResponse | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    const timer = window.setTimeout(
      async () => {
        try {
          const result = await listNotebookEntries({
            search: search.trim(),
            limit: PAGE_SIZE,
            offset,
          });
          if (active) setPage(result);
        } catch (err) {
          if (active) setError(err instanceof Error ? err.message : String(err));
        }
      },
      search ? 200 : 0
    );
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [search, offset, retry]);
  function goToPage(nextOffset: number) {
    setPage(null);
    setError("");
    setOffset(nextOffset);
  }

  return (
    <section className="space-y-2 rounded-lg border border-border p-3">
      <input
        type="search"
        className="w-full rounded-lg border border-border bg-background px-3 py-2 text-sm"
        aria-label={t("Search questions by content")}
        placeholder={t("Search questions by content")}
        value={search}
        onChange={event => {
          setSearch(event.target.value);
          goToPage(0);
        }}
      />
      {error ? (
        <div role="alert" className="text-sm">
          {error}{" "}
          <button
            type="button"
            className="underline"
            onClick={() => {
              setError("");
              setRetry(r => r + 1);
            }}
          >
            {t("Retry")}
          </button>
        </div>
      ) : !page ? (
        <p role="status" className="text-sm text-muted-foreground">
          {t("Loading…")}
        </p>
      ) : !page.items.length ? (
        <p className="text-sm text-muted-foreground">{t("No matching questions")}</p>
      ) : (
        <ul className="max-h-48 divide-y divide-border overflow-y-auto">
          {page.items.map(entry => {
            const selected = selectedIds.has(entry.id);
            return (
              <li key={entry.id}>
                <button
                  type="button"
                  className="flex w-full items-center gap-2 rounded px-1 py-2 text-left text-sm hover:bg-muted disabled:opacity-50"
                  disabled={selected || selectedIds.size >= 200}
                  onClick={() => onAdd(entry.id, entry.question,
                    entry.parts?.reduce((sum, part) => sum + part.points, 0) || 1)}
                >
                  {selected ? <Check size={14} /> : <Plus size={14} />}
                  <span className="line-clamp-2 flex-1">{entry.question}</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {page && page.total > PAGE_SIZE && (
        <div className="flex items-center justify-end gap-3 text-xs">
          <button
            type="button"
            disabled={!offset}
            className="disabled:opacity-50"
            onClick={() => goToPage(offset - PAGE_SIZE)}
          >
            {t("Previous")}
          </button>
          <span>
            {Math.floor(offset / PAGE_SIZE) + 1} / {Math.ceil(page.total / PAGE_SIZE)}
          </span>
          <button
            type="button"
            disabled={offset + PAGE_SIZE >= page.total}
            className="disabled:opacity-50"
            onClick={() => goToPage(offset + PAGE_SIZE)}
          >
            {t("Next")}
          </button>
        </div>
      )}
    </section>
  );
}
