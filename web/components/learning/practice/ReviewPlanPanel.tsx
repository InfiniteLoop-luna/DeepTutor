'use client'

import { useState, type FormEvent } from 'react'
import { addDays, format } from 'date-fns'
import { CalendarDays, ChevronDown } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { browserTimeZone } from '@/lib/datetime'
import { PracticeRequestError, saveReviewPlan, type ReviewPlan } from '@/lib/practice-api'

const INPUT = 'mt-1 h-9 w-full min-w-0 rounded-lg border border-border bg-background px-2 text-foreground'

export function ReviewPlanPanel({
  plan, remainingNew, remainingSprint, chapters, onRefresh,
}: {
  plan: ReviewPlan
  remainingNew?: number | null
  remainingSprint?: number
  chapters: { id: string; label: string }[]
  onRefresh: () => Promise<void>
}) {
  const { t } = useTranslation()
  const [draft, setDraft] = useState<ReviewPlan | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState(false)
  const [saved, setSaved] = useState(false)
  const today = new Date()
  const minDate = format(addDays(today, 1), 'yyyy-MM-dd')
  const maxDate = format(addDays(today, 365), 'yyyy-MM-dd')
  const active = plan.exam_date && plan.exam_date >= minDate

  function toggle() {
    if (saving) return
    setSaved(false)
    setError('')
    setConflict(false)
    setDraft(draft ? null : {
      ...plan, exam_date: active ? plan.exam_date : null, section_ids: active ? plan.section_ids : [],
    })
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!draft || saving) return
    const values = new FormData(event.currentTarget)
    setSaving(true)
    setError('')
    try {
      await saveReviewPlan({
        ...draft,
        desired_retention: Number(values.get('target')) / 100,
        daily_new_limit: values.get('limit') === '' ? null : Number(values.get('limit')),
        section_ids: draft.exam_date ? draft.section_ids : [],
        timezone: browserTimeZone(),
      })
      await onRefresh()
      setDraft(null)
      setSaved(true)
    } catch (err) {
      const stale = err instanceof PracticeRequestError && err.status === 409
      setConflict(stale)
      setError(stale ? t('This review plan changed in another tab.') : t('Save failed. Your edits are kept. Try again.'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="mt-3 border-t border-border/70 pt-3 text-xs">
      <button
        type="button" aria-expanded={Boolean(draft)} onClick={toggle} disabled={saving}
        className="flex w-full flex-wrap items-center gap-2 text-left font-medium"
      >
        <CalendarDays size={15} className="text-primary" />
        {t('Review plan')}
        <span className="rounded-md bg-muted px-2 py-1 tabular-nums">
          {`FSRS-5 · ${Math.round(plan.desired_retention * 100)}%`}
        </span>
        {remainingNew != null && (
          <span className="text-muted-foreground">{t('New questions left today · {{count}}', { count: remainingNew })}</span>
        )}
        {active && (
          <span className="text-primary">
            {plan.exam_date} · {t('Exam sprint · {{count}} remaining', { count: remainingSprint ?? 0 })}
          </span>
        )}
        <ChevronDown size={14} className={`ml-auto transition-transform ${draft ? 'rotate-180' : ''}`} />
      </button>
      {saved && <p className="mt-2 text-primary" role="status">{t('Saved')}</p>}
      {draft && (
        <form onSubmit={submit} className="mt-3 rounded-xl border border-border bg-muted/20 p-3">
          <fieldset disabled={saving} className="min-w-0 space-y-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="min-w-0">
                {t('Target retention (%)')}
                <input className={INPUT} name="target" type="number" min={70} max={99} required
                  defaultValue={Math.round(draft.desired_retention * 100)} />
              </label>
              <label className="min-w-0">
                {t('Daily new question limit')}
                <input className={INPUT} name="limit" type="number" min={0} max={500}
                  placeholder={t('No limit')} defaultValue={draft.daily_new_limit ?? ''} />
              </label>
            </div>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={draft.balance} className="accent-primary"
                onChange={event => setDraft({ ...draft, balance: event.target.checked })} />
              {t('Spread reviews across nearby days')}
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={draft.verify_stubborn} className="accent-primary"
                onChange={event => setDraft({ ...draft, verify_stubborn: event.target.checked })} />
              {t('Require a correct variant after 3 review lapses')}
            </label>
            <p className="leading-relaxed text-muted-foreground">
              {t('The target applies after each rating. Due mistakes always stay in the queue.')}
            </p>
            <div className="border-t border-border pt-3">
              <label className="block">
                {t('Exam date')} · {t('Optional')}
                <input type="date" aria-label={t('Exam date')} min={minDate} max={maxDate}
                  value={draft.exam_date ?? ''} className={INPUT}
                  onChange={event => setDraft({ ...draft, exam_date: event.target.value || null })} />
              </label>
              {draft.exam_date && (
                <>
                  <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                    <span>{t('Exam scope')}</span>
                    <button type="button" className="text-primary" onClick={() => setDraft({ ...draft, exam_date: null, section_ids: [] })}>
                      {t('Remove exam date')}
                    </button>
                  </div>
                  <p className="my-2 text-muted-foreground">
                    {t('Leave chapters unchecked to review the whole bank before the exam.')}
                  </p>
                  <div className="max-h-44 space-y-1 overflow-auto">
                    {chapters.map(({ id, label }) => (
                      <label key={id} className="flex items-center gap-2 rounded-md p-1.5 hover:bg-muted">
                        <input type="checkbox" checked={draft.section_ids.includes(id)}
                          className="accent-primary" onChange={event => setDraft({
                            ...draft, section_ids: event.target.checked
                              ? [...draft.section_ids, id] : draft.section_ids.filter(key => key !== id),
                          })} />
                        {label}
                      </label>
                    ))}
                  </div>
                </>
              )}
            </div>
            {error && <p className="text-destructive" role="alert">{error}</p>}
            <div className="flex items-center justify-end gap-2">
              <button type="button" onClick={toggle} className="rounded-lg px-3 py-2 hover:bg-muted">{t('Cancel')}</button>
              {conflict ? (
                <button type="button" className="rounded-lg border border-border px-3 py-2"
                  onClick={() => { toggle(); void onRefresh() }}>{t('Reload')}</button>
              ) : (
                <button type="submit" className="rounded-lg bg-primary px-4 py-2 font-medium text-primary-foreground disabled:opacity-50">
                  {saving ? t('Saving changes...') : t('Save')}
                </button>
              )}
            </div>
          </fieldset>
        </form>
      )}
    </div>
  )
}
