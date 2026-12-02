'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { useTranslation } from 'react-i18next'
import { BookOpen, Search } from 'lucide-react'
import MarkdownRenderer from '@/components/common/MarkdownRenderer'
import { practiceMarkdown } from '@/lib/practice-content'
import { getLocalExercises, PracticeRequestError, type LocalExercise, type LocalExercisePage, type LocalExerciseSubject } from '@/lib/practice-api'
import { practiceRoute } from '@/lib/learning-routes'
import { LearningEmptyState, LearningErrorState, LearningShell, LearningSkeleton } from '../LearningShell'

const PAGE_SIZE = 10
const buttonClass = 'rounded-lg border border-border px-3 py-2 text-sm hover:bg-muted disabled:opacity-40'

export function LocalExerciseWorkspace() {
  const { t } = useTranslation()
  return (
    <LearningShell title={t('Local exercise bank')} subtitle={t('Get exercises from study materials')}
      action={<Link href={practiceRoute()} className={buttonClass}>{t('Back to daily review')}</Link>}>
      <div className="mt-6"><LocalExerciseBank /></div>
    </LearningShell>
  )
}

export function LocalExerciseBank() {
  const { t } = useTranslation()
  const [draft, setDraft] = useState('')
  const [filter, setFilter] = useState<{ subject: LocalExerciseSubject; q: string; offset: number }>({
    subject: 'math', q: '', offset: 0,
  })
  const [version, setVersion] = useState(0)
  const { subject, q, offset } = filter
  const queryKey = JSON.stringify([subject, q, offset, version])
  const [response, setResponse] = useState<{
    key: string; value?: LocalExercisePage; error?: 'access' | 'load'
  } | null>(null)
  const current = response?.key === queryKey ? response : null
  const page = current?.value

  // Filters are sent only to the native local endpoint. Don't retain old results
  // through a scope change, and don't expose older answers after a late request.
  useEffect(() => {
    const controller = new AbortController()
    getLocalExercises(subject, q, offset, PAGE_SIZE, controller.signal).then(value => {
      if (controller.signal.aborted) return
      if (offset > 0 && value.configured && value.total <= offset) {
        setFilter(previous => ({ ...previous, offset: 0 }))
      } else {
        setResponse({ key: queryKey, value })
      }
    }).catch(err => {
      if (!controller.signal.aborted) setResponse({ key: queryKey,
        error: err instanceof PracticeRequestError && [401, 403].includes(err.status) ? 'access' : 'load',
      })
    })
    return () => controller.abort()
  }, [subject, q, offset, queryKey])

  const changeSubject = (next: LocalExerciseSubject) => setFilter({ subject: next, q: draft.trim(), offset: 0 })
  const turnPage = (next: number) => setFilter(previous => ({ ...previous, offset: next }))
  return (
    <section aria-label={t('Local exercise bank')} className="space-y-5">
      <p className="text-sm leading-relaxed text-muted-foreground">
        {t('Browse current-grade questions directly from local materials. No sync or AI generation; browsing does not record an attempt.')}
      </p>
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label={t('Exercise subject')}>
        {(['math', 'physics'] as const).map(value => (
          <button key={value} type="button" onClick={() => changeSubject(value)} aria-pressed={value === subject}
            className={`${buttonClass} ${value === subject ? 'border-primary bg-primary/10 font-medium text-primary' : ''}`}>
            {value === 'math' ? t('Mathematics') : t('Physics')}
          </button>
        ))}
      </div>
      <form role="search" onSubmit={event => {
        event.preventDefault()
        setFilter({ subject, q: draft.trim(), offset: 0 })
      }} className="flex gap-2">
        <input type="search" aria-label={t('Exercise keyword')} placeholder={t('Search by question, topic or source')}
          maxLength={100} value={draft} onChange={event => setDraft(event.target.value)}
          className="min-w-0 flex-1 rounded-lg border border-border bg-background px-3 py-2 text-sm" />
        <button type="submit" className={`${buttonClass} inline-flex items-center gap-2`}><Search size={15} />{t('Search')}</button>
      </form>
      {!current ? <LearningSkeleton count={2} /> : current.error ? (
        <LearningErrorState message={current.error === 'access' ? t('This exercise bank is not available to this session.') : t('Local exercises could not be loaded.')}
          onRetry={() => setVersion(v => v + 1)} />
      ) : page && !page.configured ? (
        <LearningEmptyState title={t('No local exercise source is configured.')} description={t('Connect a local study-materials folder on the DeepTutor server. No upload is needed.')} />
      ) : page && (
        <>
          <p role="status" className="text-sm text-muted-foreground">
            {t('Grade: {{grade}} · {{total}} matching exercises', { grade: t(gradeLabels[page.grade] ?? page.grade), total: page.total })}
          </p>
          {page.items.length ? page.items.map(item => <ExerciseCard key={item.id} item={item} />)
            : <LearningEmptyState title={t('No matching local exercises.')} description={t('Try another keyword or subject. Only eligible, structured questions are shown.')} />}
          {page.total > PAGE_SIZE && (
            <nav aria-label={t('Exercise result pages')} className="flex flex-wrap items-center justify-between gap-3">
              <button type="button" disabled={offset === 0} onClick={() => turnPage(Math.max(0, offset - PAGE_SIZE))} className={buttonClass}>{t('Previous page')}</button>
              <span className="text-sm tabular-nums">{Math.floor(offset / PAGE_SIZE) + 1} / {Math.ceil(page.total / PAGE_SIZE)}</span>
              <button type="button" disabled={offset + PAGE_SIZE >= page.total} onClick={() => turnPage(offset + PAGE_SIZE)} className={buttonClass}>{t('Next page')}</button>
            </nav>
          )}
        </>
      )}
    </section>
  )
}

const gradeLabels: Record<string, string> = { 'high-1': 'Senior high year 1', 'high-2': 'Senior high year 2', 'high-3': 'Senior high year 3' }

function ExerciseCard({ item }: { item: LocalExercise }) {
  const { t } = useTranslation()
  return (
    <article className="space-y-3 rounded-xl border border-border bg-card p-5">
      <h3 className="flex flex-wrap items-center gap-2 text-sm font-medium">
        <BookOpen size={15} className="shrink-0 text-primary" />
        {item.source_label}
        <span className="text-xs text-muted-foreground">{t('p. {{page}} · {{number}}', { page: item.page, number: item.number })}</span>
      </h3>
      <div className="break-words text-[15px] leading-7">
        <MarkdownRenderer
          learningTextSize={16}
          content={practiceMarkdown(item.stem)}
          variant="prose"
          className="text-[15px] leading-7 [overflow-wrap:anywhere]"
          allowHtml={false}
          enableMath
        />
      </div>
      {item.types.length > 0 && <ul className="flex flex-wrap gap-2">
        {item.types.map(tag => <li key={tag} className="rounded-md bg-muted px-2 py-1 text-xs">{tag}</li>)}
      </ul>}
      <div className="space-y-2 border-t border-border pt-3 text-sm">
        {item.source_answer && <Explanation label={t('Source answer')} text={item.source_answer} />}
        {item.checked_solution && <Explanation label={t('Reviewed AI solution (not a source answer)')} text={item.checked_solution} />}
        {!item.source_answer && !item.checked_solution &&
          <p className="text-xs text-muted-foreground">{t('No source answer or reviewed AI solution is available here.')}</p>}
      </div>
    </article>
  )
}

function Explanation({ label, text }: { label: string; text: string }) {
  return (
    <details>
      <summary className="cursor-pointer font-medium text-primary">{label}</summary>
      <div className="mt-2 break-words text-sm leading-6">
        <MarkdownRenderer
          learningTextSize={16}
          content={practiceMarkdown(text)}
          variant="prose"
          className="text-sm leading-6 [overflow-wrap:anywhere]"
          allowHtml={false}
          enableMath
        />
      </div>
    </details>
  )
}
