"use client";

import { useState, type FormEvent } from "react";
import { ChevronDown, ChevronUp, GripVertical, Minus, Plus, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import Modal from "@/components/common/Modal";
import {
  PracticeRequestError,
  updatePracticeSet,
  type PracticeSetDetail,
} from "@/lib/practice-api";
import PracticeSetBankSearch from "./PracticeSetBankSearch";

const button =
  "rounded-lg border border-border px-3 py-1.5 text-sm hover:bg-muted disabled:opacity-50";
const iconButton = "rounded p-1.5 hover:bg-muted disabled:opacity-30";
const input = "rounded-lg border border-border bg-background px-3 py-1.5 text-sm";
const dragType = "application/x-deeptutor-practice-question";

export default function PracticeSetEditor({
  detail,
  onClose,
  onReload,
  onSaved,
}: {
  detail: PracticeSetDetail;
  onClose: () => void;
  onReload: () => Promise<void>;
  onSaved: () => void;
}) {
  const { t } = useTranslation();
  const [name, setName] = useState(detail.name);
  const [duration, setDuration] = useState(String(detail.duration_minutes ?? ""));
  const initialNotes = typeof detail.blueprint.notes === "string" ? detail.blueprint.notes : "";
  const [notes, setNotes] = useState(initialNotes);
  const [items, setItems] = useState(() =>
    detail.items.map(item => ({ ...item, points: String(item.points) }))
  );
  const [addOpen, setAddOpen] = useState(false);
  const [pending, setPending] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [error, setError] = useState("");
  const valid =
    name.trim() &&
    items.length > 0 &&
    items.length <= 200 &&
    items.every(item => Number.isFinite(Number(item.points)) && Number(item.points) > 0) &&
    (!duration || (Number.isSafeInteger(Number(duration)) && Number(duration) > 0));

  function move(from: number, to: number) {
    if (from < 0 || to < 0 || from === to || to >= items.length) return;
    const ordered = items.slice();
    const [moved] = ordered.splice(from, 1);
    ordered.splice(to, 0, moved);
    setItems(ordered);
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!valid || pending || conflict) return;
    setPending(true);
    setError("");
    try {
      const blueprint = { ...detail.blueprint };
      if (notes !== initialNotes) {
        if (notes.trim()) blueprint.notes = notes.trim();
        else delete blueprint.notes;
      }
      await updatePracticeSet(detail.id, {
        version: detail.version,
        name: name.trim(),
        duration_minutes: duration ? Number(duration) : null,
        blueprint,
        items: items.map(({ entry_id, points }) => ({ entry_id, points: Number(points) })),
      });
      onSaved();
    } catch (err) {
      if (err instanceof PracticeRequestError && err.status === 409) setConflict(true);
      else setError(err instanceof Error ? err.message : String(err));
    } finally {
      setPending(false);
    }
  }

  async function reload() {
    setPending(true);
    setError("");
    try {
      await onReload();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setPending(false);
    }
  }

  return (
    <Modal
      isOpen
      width="xl"
      title={t("practiceSet.edit")}
      onClose={pending ? () => {} : onClose}
      closeOnBackdrop={false}
    >
      <form onSubmit={save} className="p-4">
        <fieldset disabled={pending} className="space-y-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_12rem]">
            <label className="flex flex-col gap-1 text-sm">
              {t("Practice set name")}
              <input
                data-autofocus
                className={input}
                required
                maxLength={100}
                value={name}
                onChange={e => setName(e.target.value)}
              />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              {t("practiceSet.duration")}
              <input
                type="number"
                min={1}
                step={1}
                className={input}
                value={duration}
                onChange={e => setDuration(e.target.value)}
              />
            </label>
          </div>
          <label className="flex flex-col gap-1 text-sm">
            {t("practiceSet.blueprintNotes")}
            <textarea
              rows={2}
              className={input}
              value={notes}
              onChange={e => setNotes(e.target.value)}
            />
          </label>
          <div className="flex items-center justify-between">
            <h4 className="text-sm font-semibold">
              {t("Questions")} ({items.length}/200)
            </h4>
            <button
              type="button"
              aria-expanded={addOpen}
              className={button}
              onClick={() => setAddOpen(!addOpen)}
            >
              {addOpen ? (
                <Minus size={14} className="me-1 inline" />
              ) : (
                <Plus size={14} className="me-1 inline" />
              )}
              {t("practiceSet.addQuestions")}
            </button>
          </div>
          {addOpen && (
            <PracticeSetBankSearch
              selectedIds={new Set(items.map(item => item.entry_id))}
              onAdd={(entry_id, question, points) =>
                setItems([...items, { entry_id, question, points: String(points) }])
              }
            />
          )}
          <ol aria-label={t("Questions")} className="space-y-2">
            {items.map((item, index) => (
              <li
                key={item.entry_id}
                className="flex flex-wrap items-center gap-2 rounded-lg border border-border p-2"
                onDragOver={event => {
                  if (event.dataTransfer.types.includes(dragType)) event.preventDefault();
                }}
                onDrop={event => {
                  event.preventDefault();
                  const id = Number(event.dataTransfer.getData(dragType));
                  move(
                    items.findIndex(row => row.entry_id === id),
                    index
                  );
                }}
              >
                <span
                  aria-hidden
                  draggable
                  className="cursor-grab text-muted-foreground"
                  onDragStart={event => {
                    event.dataTransfer.effectAllowed = "move";
                    event.dataTransfer.setData(dragType, String(item.entry_id));
                  }}
                >
                  <GripVertical size={16} />
                </span>
                <span className="min-w-[10rem] flex-1 break-words text-sm">
                  {index + 1}. {item.question}
                </span>
                <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
                  {t("practiceSet.points")}
                  <input
                    className={`${input} w-20`}
                    type="number"
                    required
                    min={0}
                    step="any"
                    value={item.points}
                    onChange={e =>
                      setItems(
                        items.map(row =>
                          row.entry_id === item.entry_id ? { ...row, points: e.target.value } : row
                        )
                      )
                    }
                  />
                </label>
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    className={iconButton}
                    aria-label={t("Move up")}
                    disabled={!index}
                    onClick={() => move(index, index - 1)}
                  >
                    <ChevronUp size={16} />
                  </button>
                  <button
                    type="button"
                    className={iconButton}
                    aria-label={t("Move down")}
                    disabled={index === items.length - 1}
                    onClick={() => move(index, index + 1)}
                  >
                    <ChevronDown size={16} />
                  </button>
                  <button
                    type="button"
                    className={iconButton}
                    aria-label={t("Remove")}
                    onClick={() => setItems(items.filter(row => row.entry_id !== item.entry_id))}
                  >
                    <X size={16} />
                  </button>
                </div>
              </li>
            ))}
          </ol>
          {conflict && (
            <div role="alert" className="space-y-2 rounded-lg border border-border p-3 text-sm">
              <p>{t("practiceSet.versionConflict")}</p>
              <button type="button" className={button} onClick={() => void reload()}>
                {t("practiceSet.discardReload")}
              </button>
            </div>
          )}
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          <div className="flex justify-end gap-2">
            <button type="button" className={button} onClick={onClose}>
              {t("Cancel")}
            </button>
            <button
              type="submit"
              disabled={!valid || conflict}
              className="rounded-lg bg-primary px-3 py-1.5 text-sm text-primary-foreground disabled:opacity-40"
            >
              {t("Save changes")}
            </button>
          </div>
        </fieldset>
      </form>
    </Modal>
  );
}
