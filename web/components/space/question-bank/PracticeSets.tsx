"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { ClipboardList, Play, Timer } from "lucide-react";
import Modal from "@/components/common/Modal";
import { useTranslation } from "react-i18next";
import { notify } from "@/lib/notifications";
import PracticeSetEditor from "./PracticeSetEditor";
import PracticeSetAssembler from "./PracticeSetAssembler";
import QuestionPrintPreview from "./QuestionPrintPreview";
import {
  createPracticeSet,
  deletePracticeSet,
  getPracticeSet,
  getPracticeWorksheet,
  listPracticeSets,
  type PracticeWorksheet,
  type PracticeSetDetail,
  type SavedPracticeSet,
} from "@/lib/practice-api";

const BUTTON =
  "rounded-lg border border-border px-3 py-1.5 text-sm hover:bg-muted disabled:opacity-50";
const INPUT = "min-w-0 flex-1 rounded-lg border border-border bg-background px-3 py-1.5 text-sm";

export function SavePracticeSet({ ids, onSaved }: { ids: number[]; onSaved: () => void }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [pending, setPending] = useState(false);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending || !name.trim() || !ids.length) return;
    setPending(true);
    try {
      await createPracticeSet(name, ids);
      setName("");
      setOpen(false);
      notify(t("Practice set saved"), { tone: "success" });
      onSaved();
    } catch (error) {
      notify(String(error instanceof Error ? error.message : error), { tone: "error" });
    } finally {
      setPending(false);
    }
  }

  if (!ids.length) return null;
  if (!open) {
    return (
      <button type="button" className={BUTTON} onClick={() => setOpen(true)}>
        {t("Save practice set")}
      </button>
    );
  }
  return (
    <form onSubmit={save} className="flex max-w-full items-center gap-2">
      <input
        autoFocus
        className={INPUT}
        aria-label={t("Practice set name")}
        placeholder={t("Practice set name")}
        value={name}
        maxLength={100}
        onChange={event => setName(event.target.value)}
      />
      <button type="submit" disabled={pending || !name.trim()} className={BUTTON}>
        {t("Save")}
      </button>
      <button type="button" className={BUTTON} onClick={() => setOpen(false)}>
        {t("Cancel")}
      </button>
    </form>
  );
}

export function PracticeSets({
  onStart,
  onOpenPaper,
  onStartExam,
  focusId,
  requestedAction,
  onActionHandled,
}: {
  onStart: (ids: number[]) => void;
  onOpenPaper: (setId: string, version: number) => Promise<void>;
  onStartExam?: (setId: string, version: number, minutes: number) => Promise<void>;
  focusId?: string | null;
  requestedAction?: string | null;
  onActionHandled?: () => void;
}) {
  const { t } = useTranslation();
  const [sets, setSets] = useState<SavedPracticeSet[] | null>(null);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState<PracticeSetDetail | null>(null);
  const [exam, setExam] = useState<PracticeSetDetail | null>(null);
  const [minutes, setMinutes] = useState("");
  const [worksheet, setWorksheet] = useState<PracticeWorksheet | null>(null);
  const handled = useRef("");
  const [pending, setPending] = useState(false);

  const reload = useCallback(async () => {
    try {
      setError("");
      setSets(await listPracticeSets());
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);
  useEffect(() => {
    void reload();
  }, [reload]);

  useEffect(() => {
    if (!focusId || !sets) return;
    const key = `${focusId}/${requestedAction ?? ""}`;
    if (handled.current === key) return;
    handled.current = key;
    const target = sets.find(item => item.id === focusId);
    if (target) document.getElementById(`practice-set-${focusId}`)?.scrollIntoView?.({ block: "nearest" });
    if (!requestedAction) return;
    onActionHandled?.();
    if (!target?.entry_ids.length) {
      notify(t("No matching questions"), { tone: "error" });
    } else if (requestedAction === "practice") {
      onStart(target.entry_ids);
    } else if (requestedAction === "print") {
      void getPracticeWorksheet(target.id).then(setWorksheet, err =>
        notify(err instanceof Error ? err.message : String(err), { tone: "error" })
      );
    }
  }, [focusId, requestedAction, sets, onStart, onActionHandled, t]);

  async function run(action: () => Promise<void>) {
    setPending(true);
    try {
      await action();
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), { tone: "error" });
    } finally {
      setPending(false);
    }
  }

  if (error) {
    return (
      <div role="alert" className="rounded-xl border border-border bg-card p-4">
        <p className="mb-2 text-sm">{error}</p>
        <button type="button" className={BUTTON} onClick={() => void reload()}>
          {t("Retry")}
        </button>
      </div>
    );
  }
  if (!sets)
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {t("Loading…")}
      </p>
    );
  return (
    <>
      <PracticeSetAssembler
        onSaved={saved =>
          setSets(current => [saved, ...(current ?? []).filter(set => set.id !== saved.id)])
        }
        onStart={onStart}
        disabled={pending}
      />
      {worksheet && (
        <QuestionPrintPreview
          worksheetTitle={worksheet.name}
          durationMinutes={worksheet.duration_minutes}
          entries={worksheet.items}
          onClose={() => setWorksheet(null)}
        />
      )}
      {exam && onStartExam && (
        <Modal isOpen title={t("exam.open")} onClose={() => !pending && setExam(null)}>
          <form
            className="space-y-4 p-5"
            onSubmit={event => {
              event.preventDefault();
              if (pending || !Number.isSafeInteger(Number(minutes)) || Number(minutes) < 1) return;
              void run(async () => {
                await onStartExam(exam.id, exam.version, Number(minutes));
                setExam(null);
              });
            }}
          >
            <p className="break-words font-semibold">{exam.name}</p>
            <p className="text-sm text-muted-foreground">
              {t("paper.count", { total: exam.items.length })} ·{" "}
              {t("paper.points", { points: Number(exam.items.reduce((sum, q) => sum + q.points, 0).toFixed(2)) })}
            </p>
            <label className="flex flex-col gap-2 text-sm">
              {t("exam.duration")}
              <input
                className={INPUT}
                required
                disabled={pending}
                type="number"
                min={1}
                max={Number.MAX_SAFE_INTEGER}
                step={1}
                value={minutes}
                onChange={e => setMinutes(e.target.value)}
              />
            </label>
            <div className="flex justify-end gap-2">
              <button type="button" className={BUTTON} disabled={pending} onClick={() => setExam(null)}>
                {t("Cancel")}
              </button>
              <button
                type="submit"
                className="rounded-lg bg-primary px-3 py-1.5 text-sm text-primary-foreground disabled:opacity-40"
                disabled={pending || !exam.items.length}
              >
                {t("exam.start")}
              </button>
            </div>
          </form>
        </Modal>
      )}
      {!sets.length && (
        <div className="rounded-xl border border-dashed border-border p-8 text-center text-sm text-muted-foreground">
          {t("Select questions in the bank to save your first practice set.")}
        </div>
      )}
      <ul className="space-y-2">
        {sets.map(item => (
          <li
            key={item.id}
            id={`practice-set-${item.id}`}
            className={`flex flex-wrap items-center gap-3 rounded-xl border bg-card p-4 ${item.id === focusId ? "border-primary" : "border-border"}`}
          >
            <ClipboardList size={18} className="shrink-0 text-primary" />
            <div className="min-w-[8rem] flex-1">
              <h3 className="break-words text-sm font-semibold">{item.name}</h3>
              <p className="mt-0.5 text-xs text-muted-foreground">
                {t("paper.count", { total: item.entry_ids.length })}
              </p>
            </div>
            <button
              type="button"
              className={BUTTON}
              disabled={pending}
              onClick={() => void run(async () => setEditing(await getPracticeSet(item.id)))}
            >
              {t("practiceSet.edit")}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={pending || !item.entry_ids.length}
              onClick={() => void run(async () => setWorksheet(await getPracticeWorksheet(item.id)))}
            >
              {t("Print / PDF")}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={pending}
              onClick={() => {
                if (window.confirm(t("Delete this practice set?")))
                  void run(async () => {
                    await deletePracticeSet(item.id);
                    await reload();
                  });
              }}
            >
              {t("Delete")}
            </button>
            <button
              type="button"
              className="inline-flex items-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-40"
              disabled={pending || !item.entry_ids.length}
              onClick={() => onStart(item.entry_ids)}
            >
              <Play size={14} />
              {t("Start practice set")}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={pending || !item.entry_ids.length}
              onClick={() =>
                void run(async () => {
                  const detail = await getPracticeSet(item.id);
                  await onOpenPaper(detail.id, detail.version);
                })
              }
            >
              {t("practiceSet.openPaper")}
            </button>
            {onStartExam && (
              <button
                type="button"
                className={`${BUTTON} inline-flex items-center gap-1.5`}
                disabled={pending || !item.entry_ids.length}
                onClick={() => void run(async () => {
                  const detail = await getPracticeSet(item.id);
                  setMinutes(String(detail.duration_minutes ?? 45));
                  setExam(detail);
                })}
              >
                <Timer size={14} />
                {t("exam.open")}
              </button>
            )}
          </li>
        ))}
      </ul>
      {editing && (
        <PracticeSetEditor
          key={`${editing.id}-${editing.version}`}
          detail={editing}
          onClose={() => setEditing(null)}
          onReload={async () => setEditing(await getPracticeSet(editing.id))}
          onSaved={() => {
            setEditing(null);
            void reload();
          }}
        />
      )}
    </>
  );
}
