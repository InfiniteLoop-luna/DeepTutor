'use client'

import { useEffect, useState } from 'react'
import { Flame, Loader2, SlidersHorizontal } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import {
  ERROR_CAUSE_LABELS,
  getTextbookCatalog,
  listCategories,
  type ErrorCause,
  type NotebookCategory,
  type TextbookCatalog,
} from '@/lib/notebook-api'
import { getPracticeQueue, type PracticePriority, type PracticeQueueFilter } from '@/lib/practice-api'

const SELECT =
  'h-8 max-w-full rounded-lg border border-border bg-background px-2.5 text-xs text-foreground outline-none focus:border-primary'

const PREVIEW_LIMIT = 100

export function TodayReviewFilters({
  value,
  stubbornDue = 0,
  onChange,
  onStart,
  starting = false,
}: {
  value: PracticeQueueFilter
  stubbornDue?: number
  onChange: (next: PracticeQueueFilter) => void
  /** Start a review round using the current filter (one-click practice). */
  onStart?: () => void
  starting?: boolean
}) {
  const { t } = useTranslation()
  const [categories, setCategories] = useState<NotebookCategory[]>([])
  const [catalog, setCatalog] = useState<TextbookCatalog | null>(null)
  const [expanded, setExpanded] = useState(false)
  const [matched, setMatched] = useState<number | null>(null)
  const [previewing, setPreviewing] = useState(false)

  useEffect(() => {
    let active = true
    void Promise.allSettled([listCategories(), getTextbookCatalog()]).then(
      ([catRes, curRes]) => {
        if (!active) return
        if (catRes.status === 'fulfilled') setCategories(catRes.value)
        if (curRes.status === 'fulfilled') setCatalog(curRes.value)
      }
    )
    return () => {
      active = false
    }
  }, [])

  const scopeKey = JSON.stringify([
    value.category_id ?? null,
    value.textbook_section_id ?? '',
    value.error_cause ?? '',
    value.priority ?? 'overdue',
  ])

  useEffect(() => {
    let active = true
    setPreviewing(true)
    const timer = setTimeout(() => {
      void getPracticeQueue({ ...value, limit: PREVIEW_LIMIT })
        .then(rows => {
          if (active) setMatched(rows.length)
        })
        .catch(() => {
          if (active) setMatched(null)
        })
        .finally(() => {
          if (active) setPreviewing(false)
        })
    }, 180)
    return () => {
      active = false
      clearTimeout(timer)
    }
    // ``scopeKey`` captures every filter input; ``value`` object identity changes per render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scopeKey])

  const priority: PracticePriority = value.priority ?? 'overdue'
  const hasScopeFilter = Boolean(
    value.category_id !== undefined || value.textbook_section_id || value.error_cause
  )

  const chapterOptions: { id: string; label: string }[] = []
  if (catalog) {
    const subjects = catalog.subjects?.length
      ? catalog.subjects
      : [{ id: 'math', title: catalog.edition, edition: catalog.edition, volumes: catalog.volumes, kb_ref: '' }]
    for (const sub of subjects) {
      for (const vol of sub.volumes) {
        for (const ch of vol.chapters) {
          chapterOptions.push({
            id: ch.id,
            label: `${vol.title} · ${ch.number} ${ch.title}`,
          })
        }
      }
    }
  }

  return (
    <div className="space-y-2.5 pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div
          role="group"
          aria-label={t('Review priority')}
          className="inline-flex rounded-lg border border-border bg-muted/30 p-0.5 text-xs"
        >
          <button
            type="button"
            aria-pressed={priority === 'overdue'}
            onClick={() => onChange({ ...value, priority: 'overdue' })}
            className={`rounded-md px-2.5 py-1 transition-colors ${
              priority === 'overdue'
                ? 'bg-background font-medium text-foreground shadow-sm'
                : 'text-muted-foreground hover:text-foreground'
            }`}
          >
            {t('Overdue first')}
          </button>
          <button
            type="button"
            aria-pressed={priority === 'stubborn'}
            onClick={() => onChange({ ...value, priority: 'stubborn' })}
            className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 transition-colors ${
              priority === 'stubborn'
                ? 'bg-background font-medium text-amber-700 shadow-sm dark:text-amber-300'
                : 'text-muted-foreground hover:text-foreground'
            }`}
          >
            <Flame size={12} />
            {t('Stubborn mistakes first')}
            {stubbornDue > 0 && (
              <span className="rounded-full bg-amber-500/15 px-1.5 py-0.2 text-[10px] font-semibold tabular-nums text-amber-700 dark:text-amber-300">
                {stubbornDue}
              </span>
            )}
          </button>
        </div>

        <button
          type="button"
          aria-expanded={expanded || hasScopeFilter}
          onClick={() => setExpanded(open => !open)}
          className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs transition-colors ${
            hasScopeFilter
              ? 'border-primary/40 bg-primary/10 font-medium text-primary'
              : 'border-border text-muted-foreground hover:bg-muted/50 hover:text-foreground'
          }`}
        >
          <SlidersHorizontal size={12} />
          {t('Target focus')}
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <span role="status" aria-live="polite" className="inline-flex items-center gap-1.5">
          {previewing ? (
            <>
              <Loader2 size={12} className="animate-spin" />
              {t('Checking matching questions…')}
            </>
          ) : matched === null ? (
            t('Unable to preview this focus')
          ) : (
            t('{{count}} matching questions', { count: matched })
          )}
        </span>
        {onStart && matched !== null && matched > 0 && (
          <button
            type="button"
            disabled={starting || previewing}
            onClick={onStart}
            className="rounded-lg bg-primary px-2.5 py-1 text-xs font-medium text-primary-foreground disabled:opacity-50"
          >
            {starting ? t('Starting…') : t('Practice {{count}} matching', { count: matched })}
          </button>
        )}
      </div>

      {(expanded || hasScopeFilter) && (
        <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border/80 bg-muted/20 p-2.5">
          <select
            aria-label={t('Target category')}
            value={value.category_id !== undefined ? String(value.category_id) : ''}
            onChange={event =>
              onChange({
                ...value,
                category_id: event.target.value ? Number(event.target.value) : undefined,
              })
            }
            className={SELECT}
          >
            <option value="">{t('All categories')}</option>
            {categories.map(cat => (
              <option key={cat.id} value={cat.id}>
                {cat.name} ({cat.entry_count})
              </option>
            ))}
          </select>

          {chapterOptions.length > 0 && (
            <select
              aria-label={t('Target textbook chapter')}
              value={value.textbook_section_id ?? ''}
              onChange={event =>
                onChange({ ...value, textbook_section_id: event.target.value || undefined })
              }
              className={`${SELECT} max-w-[240px]`}
            >
              <option value="">{t('All textbook chapters')}</option>
              {chapterOptions.map(ch => (
                <option key={ch.id} value={ch.id}>
                  {ch.label}
                </option>
              ))}
            </select>
          )}

          <select
            aria-label={t('Target error cause')}
            value={value.error_cause ?? ''}
            onChange={event =>
              onChange({
                ...value,
                error_cause: (event.target.value as ErrorCause | '') || undefined,
              })
            }
            className={SELECT}
          >
            <option value="">{t('All error causes')}</option>
            {(Object.entries(ERROR_CAUSE_LABELS) as [ErrorCause, string][]).map(
              ([cause, labelText]) => (
                <option key={cause} value={cause}>
                  {t(labelText)}
                </option>
              )
            )}
          </select>

          {hasScopeFilter && (
            <button
              type="button"
              onClick={() =>
                onChange({
                  priority: value.priority,
                })
              }
              className="px-2 py-1 text-xs text-muted-foreground hover:text-foreground hover:underline"
            >
              {t('Clear filters')}
            </button>
          )}
        </div>
      )}
    </div>
  )
}
