'use client'

import Link from 'next/link'
import { useCallback, useEffect, useRef, useState } from 'react'
import QuestionParts from './QuestionParts'
import { useTranslation } from 'react-i18next'
import { Clock3, Flag, ImagePlus, X } from 'lucide-react'
import Markdown from '@/components/common/MarkdownRenderer'
import { questionBankRoute } from '@/lib/learning-routes'
import { ERROR_CAUSE_LABELS } from '@/lib/notebook-api'
import {
  addExamMistakes,
  getPracticeExam,
  gradeExamQuestion,
  gradePendingExam,
  PracticeRequestError,
  savePracticeExam,
  submitPracticeExam,
  type PracticeAnswerImageUpload,
  type PracticeExam,
  type PracticeExamAnswer,
  type PracticeExamPatch,
  type PracticeExamQuestion,
} from '@/lib/practice-api'
import { hasOriginalPdfQuestion, practiceMarkdown } from '@/lib/practice-content'
import { readFileAsBase64 } from '@/lib/quiz-judge'
import { randomUuid } from '@/lib/random-uuid'
import { LearningErrorState, LearningShell, LearningSkeleton } from '../LearningShell'

const BUTTON =
  'inline-flex items-center justify-center gap-1.5 rounded-lg border border-border px-3 py-2 text-sm hover:bg-muted disabled:opacity-40'
const PRIMARY =
  'rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground hover:opacity-90 disabled:opacity-40'
const IMAGE_LIMIT = 4
const MAX_MIB = 4
const IMAGE_SIZE = MAX_MIB + ' MiB'

function message(error: unknown) {
  return error instanceof Error ? error.message : String(error)
}

function answered(item: PracticeExamAnswer) {
  return !!item.answer.trim() || item.answer_images.length > 0
}

type ExamProps = {
  exam: PracticeExam
  workspaceId: string
  onResult: (exam: PracticeExam) => void
}

export function ExamSession({ id, workspaceId }: { id: string; workspaceId: string }) {
  return <ExamPage key={workspaceId + '/' + id} id={id} workspaceId={workspaceId} />
}

function ExamPage({ id, workspaceId }: { id: string; workspaceId: string }) {
  const { t } = useTranslation()
  const [exam, setExam] = useState<PracticeExam | null>(null)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    let active = true
    getPracticeExam(id, workspaceId).then(
      data => {
        if (active) setExam(data)
      },
      err => {
        if (active) setError(message(err))
      }
    )
    return () => {
      active = false
    }
  }, [id, workspaceId, retry])

  function reload() {
    setSaving(false)
    setExam(null)
    setError('')
    setRetry(n => n + 1)
  }
  const finish = useCallback((result: PracticeExam) => {
    setSaving(false)
    setExam(result)
  }, [])
  return (
    <LearningShell
      title={exam?.name ?? t('exam.card')}
      subtitle={
        exam &&
        [
          t('exam.session', { minutes: exam.duration_minutes }),
          t('paper.count', { total: exam.items.length }),
        ].join(' · ')
      }
      back={exam?.submitted_at !== null}
      action={
        <Link
          href={questionBankRoute(
            new URLSearchParams({ view: 'sets', dt_workspace: workspaceId }),
            workspaceId
          )}
          aria-disabled={saving}
          onClick={event => {
            if (saving) event.preventDefault()
          }}
          className={BUTTON + ' aria-disabled:opacity-40'}
        >
          {t('paper.back')}
        </Link>
      }
    >
      {error && <LearningErrorState message={error} onRetry={reload} />}
      {!exam && !error && <LearningSkeleton />}
      {exam &&
        (exam.submitted_at === null ? (
          <ExamSheet
            exam={exam}
            workspaceId={workspaceId}
            onResult={finish}
            onSaving={setSaving}
            reload={reload}
          />
        ) : (
          <ExamReport exam={exam} workspaceId={workspaceId} onResult={finish} />
        ))}
    </LearningShell>
  )
}

function Countdown({ until, onTimeout }: { until: number; onTimeout: () => void }) {
  const { t } = useTranslation()
  const [left, setLeft] = useState(() => Math.max(0, Math.ceil((until - Date.now()) / 1000)))
  const fired = useRef(false)
  useEffect(() => {
    function tick() {
      const remaining = Math.max(0, Math.ceil((until - Date.now()) / 1000))
      setLeft(remaining)
      if (!remaining && !fired.current) {
        fired.current = true
        onTimeout()
      }
    }
    const timer = window.setInterval(tick, 250)
    document.addEventListener('visibilitychange', tick)
    tick()
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', tick)
    }
  }, [until, onTimeout])
  const time = [Math.floor(left / 60), left % 60].map(v => String(v).padStart(2, '0')).join(':')
  return (
    <span
      role="timer"
      className={
        'inline-flex items-center gap-1.5 font-medium tabular-nums ' +
        (left < 60 ? 'text-destructive' : '')
      }
    >
      <Clock3 size={16} /> {t('exam.left')} {time}
    </span>
  )
}

function ExamSheet({
  exam,
  workspaceId,
  onResult,
  onSaving,
  reload,
}: ExamProps & { onSaving: (saving: boolean) => void; reload: () => void }) {
  const { t } = useTranslation()
  const [items, setItems] = useState(exam.items)
  const [until] = useState(() => Date.now() + (exam.deadline_at - exam.server_now) * 1000)
  const [index, setIndex] = useState(() =>
    Math.max(
      0,
      items.findIndex(item => !answered(item))
    )
  )
  const [confirm, setConfirm] = useState(false)
  const [saving, setSaving] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [expired, setExpired] = useState(false)
  const [failure, setFailure] = useState<{
    conflict: boolean
    submitted: boolean
    reason: string
  } | null>(null)
  const [uploading, setUploading] = useState(false)
  const queue = useRef({
    version: exam.version,
    pending: new Map<number, PracticeExamPatch>(),
    busy: false,
    submit: false,
    blocked: false,
    delay: 0,
  })

  // Keep a single request in flight. A newer edit supersedes only its own entry.
  // Submission takes the next version and includes any remaining unsaved answers.
  const persist = useCallback(
    async (submit = false) => {
      const q = queue.current
      window.clearTimeout(q.delay)
      q.delay = 0
      if (q.blocked) return
      if (submit) {
        q.submit = true
        setSubmitting(true)
      }
      if (q.busy || !(q.pending.size || q.submit)) return
      q.busy = true
      setFailure(null)
      onSaving(true)
      let batch: PracticeExamPatch[] = []
      try {
        while (q.pending.size || q.submit) {
          batch = Array.from(q.pending.values())
          q.pending.clear()
          const request = q.submit ? submitPracticeExam : savePracticeExam
          const result = await request(exam.id, q.version, batch, workspaceId)
          if (result.submitted_at !== null) {
            q.blocked = true
            onResult(result)
            return
          }
          if (request === submitPracticeExam) throw new Error(t('exam.unsaved'))
          q.version = result.version
        }
        setSaving(false)
        onSaving(false)
      } catch (error) {
        // A failed write must remain retryable without undoing edits made in flight.
        for (const patch of batch) {
          q.pending.set(patch.entry_id, { ...patch, ...q.pending.get(patch.entry_id) })
        }
        q.blocked = error instanceof PracticeRequestError && error.status === 409
        setFailure({ conflict: q.blocked, submitted: q.submit, reason: message(error) })
        q.submit = false
        setSubmitting(false)
        if (!q.pending.size) onSaving(false)
      } finally {
        q.busy = false
      }
    },
    [exam.id, workspaceId, onResult, onSaving, t]
  )

  const timeout = useCallback(() => {
    setExpired(true)
    void persist(true)
  }, [persist])
  useEffect(() => {
    const q = queue.current
    function warn(event: BeforeUnloadEvent) {
      if (!q.blocked && (q.pending.size || q.busy)) event.preventDefault()
    }
    function flush() {
      if (document.hidden && q.delay) void persist()
    }
    window.addEventListener('beforeunload', warn)
    document.addEventListener('visibilitychange', flush)
    return () => {
      window.removeEventListener('beforeunload', warn)
      document.removeEventListener('visibilitychange', flush)
      if (q.delay) void persist()
    }
  }, [persist])

  const item = items[index]
  const count = items.filter(answered).length
  function change(patch: Partial<PracticeExamAnswer>, debounce = false) {
    const q = queue.current
    if (q.blocked || q.submit || expired) return
    const { entry_id } = item
    const next = { entry_id, ...q.pending.get(entry_id), ...patch }
    q.pending.set(entry_id, next)
    setItems(prev => prev.map(row => (row.entry_id === entry_id ? { ...row, ...next } : row)))
    setSaving(true)
    onSaving(true)
    // Bound the delay even for continuous typing. Once time is up the server
    // deliberately ignores the submit payload and grades only saved answers.
    if (!debounce || until - Date.now() < 5000) void persist()
    else if (!q.delay) q.delay = window.setTimeout(() => void persist(), 350)
  }

  const locked = submitting || expired || uploading || !!failure?.conflict
  return (
    <>
      <div className="sticky top-0 z-10 mb-4 space-y-2 border-b border-border bg-background py-3 text-sm">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <Countdown until={until} onTimeout={timeout} />
          <span>{t('exam.progress', { answered: count, total: items.length })}</span>
          {!failure && (
            <span role="status" className="text-xs text-muted-foreground">
              {t(saving || submitting || uploading ? 'Saving…' : 'Saved')}
            </span>
          )}
          {!confirm && !expired && (
            <button
              className={PRIMARY + ' ml-auto'}
              disabled={locked}
              onClick={() => setConfirm(true)}
            >
              {t('exam.submit')}
            </button>
          )}
        </div>
        {expired && <p role="status">{t('exam.timeout')}</p>}
        {confirm && !expired && (
          <div className="flex flex-wrap items-center gap-2 rounded-lg bg-muted p-3">
            <p className="mr-auto">
              {t('exam.confirmHint', {
                blank: items.length - count,
                flagged: items.filter(q => q.flagged).length,
              })}
            </p>
            <button
              disabled={submitting}
              className={BUTTON}
              onClick={() => {
                setConfirm(false)
                if (failure?.submitted && !failure.conflict && !saving) setFailure(null)
              }}
            >
              {t('Cancel')}
            </button>
            <button disabled={locked} className={PRIMARY} onClick={() => void persist(true)}>
              {t('exam.confirm')}
            </button>
          </div>
        )}
        {failure && (
          <div role="alert" className="flex flex-wrap items-center gap-2 text-destructive">
            <span>
              {t(
                failure.conflict
                  ? 'exam.conflict'
                  : failure.submitted
                    ? 'These answers could not be submitted. Please review or retry.'
                    : 'exam.unsaved'
              )}{' '}
              {failure.reason}
            </span>
            <button
              className={BUTTON}
              disabled={submitting}
              onClick={() =>
                failure.conflict
                  ? reload()
                  : void persist(expired || (confirm && failure.submitted))
              }
            >
              {t(failure.conflict ? 'Reload page' : 'Retry')}
            </button>
          </div>
        )}
      </div>
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_16rem]">
        <nav
          className="rounded-xl border border-border bg-card p-4 lg:col-start-2 lg:row-start-1 lg:self-start"
          aria-label={t('exam.card')}
        >
          <h2 className="mb-3 font-semibold">{t('exam.card')}</h2>
          <div className="flex max-h-48 flex-wrap gap-2 overflow-y-auto p-1 lg:max-h-96">
            {items.map((row, i) => (
              <button
                key={row.entry_id}
                className={
                  'relative h-9 min-w-9 rounded-lg border px-1 text-sm tabular-nums aria-current:ring-2 aria-current:ring-primary aria-current:ring-offset-1 ' +
                  (answered(row)
                    ? 'border-primary/30 bg-primary/10 font-semibold text-primary'
                    : 'border-border text-muted-foreground')
                }
                aria-current={i === index ? 'step' : undefined}
                aria-label={[
                  t('paper.question', { number: i + 1 }),
                  t(answered(row) ? 'exam.answered' : 'exam.unanswered'),
                  row.flagged && t('exam.flag'),
                ]
                  .filter(Boolean)
                  .join(' · ')}
                disabled={uploading}
                onClick={() => setIndex(i)}
              >
                {i + 1}
                {row.flagged && (
                  <Flag
                    size={12}
                    className="absolute -right-1 -top-1 fill-amber-500 text-amber-600"
                  />
                )}
              </button>
            ))}
          </div>
        </nav>
        {item && (
          <section className="min-w-0 rounded-xl border border-border bg-card p-4 sm:p-6 lg:col-start-1 lg:row-start-1">
            <div className="mb-4 flex flex-wrap items-center gap-3">
              <h2 className="font-semibold">{t('paper.question', { number: index + 1 })}</h2>
              <span className="text-sm text-muted-foreground">
                {t('paper.points', { points: item.points })}
              </span>
              <button
                className={
                  BUTTON + ' ml-auto aria-pressed:bg-amber-500/10 aria-pressed:text-amber-600'
                }
                aria-pressed={item.flagged}
                disabled={locked}
                onClick={() => change({ flagged: !item.flagged })}
              >
                <Flag size={14} /> {t('exam.flag')}
              </button>
            </div>
            <ExamQuestion
              key={item.entry_id}
              item={item}
              workspaceId={workspaceId}
              disabled={locked}
              change={change}
              onUploading={setUploading}
            />
            <div className="mt-4 flex flex-wrap justify-between gap-2">
              <button
                className={BUTTON}
                disabled={!index || uploading}
                onClick={() => setIndex(index - 1)}
              >
                {t('Previous question')}
              </button>
              <button
                className={BUTTON}
                disabled={index === items.length - 1 || uploading}
                onClick={() => setIndex(index + 1)}
              >
                {t('Next question')}
              </button>
            </div>
          </section>
        )}
      </div>
    </>
  )
}

async function uploadImage(file: File): Promise<PracticeAnswerImageUpload> {
  const { base64, mime, name } = await readFileAsBase64(file)
  return { id: randomUuid().slice(0, 12), base64, mime_type: mime, filename: name }
}

function ExamQuestion({
  item,
  workspaceId,
  disabled,
  change,
  onUploading,
}: {
  item: PracticeExamQuestion
  workspaceId: string
  disabled: boolean
  change?: (patch: Partial<PracticeExamAnswer>, debounce?: boolean) => void
  onUploading?: (busy: boolean) => void
}) {
  const { t } = useTranslation()
  const [error, setError] = useState('')
  const fileInput = useRef<HTMLInputElement>(null)
  const choices = Object.entries(item.options)
  const originalPdf = hasOriginalPdfQuestion(item.question)
  const multi = item.multiple_select
  const { answer, answer_images: images } = item
  const markdown = (content: string) => (
    <Markdown
      content={practiceMarkdown(content, workspaceId)}
      allowHtml={false}
      learningTextSize={16}
    />
  )

  async function attach(files: File[]) {
    if (!change || !files.length || disabled) return
    const selected = files.slice(0, IMAGE_LIMIT - images.length)
    if (selected.some(file => !['image/jpeg', 'image/png', 'image/webp'].includes(file.type))) {
      setError(t('Choose JPEG, PNG or WebP photos.'))
      return
    }
    if (selected.some(file => file.size > MAX_MIB * 1024 * 1024)) {
      setError(t('Image is too large') + ' · ' + IMAGE_SIZE)
      return
    }
    setError('')
    onUploading?.(true)
    try {
      const added = await Promise.all(selected.map(uploadImage))
      change({ answer_images: [...images, ...added] })
    } catch (err) {
      setError(message(err))
    } finally {
      onUploading?.(false)
    }
  }

  return (
    <>
      {markdown(item.shared_stem || item.question)}
      <fieldset className="my-4 space-y-2" disabled={disabled}>
        <legend className="mb-2 text-sm font-medium">
          {t(multi ? 'Select all correct answers' : 'Your answer')}
        </legend>
        {item.parts?.length ? (
          <QuestionParts parts={item.parts} answer={answer} renderContent={markdown}
            onChange={change ? next => change({ answer: next }, true) : undefined} disabled={!!disabled || !change} results={item.result?.part_results} />
        ) : choices.length ? (
          choices.map(([key, text]) => {
            const selected = multi ? answer.split(',').includes(key) : answer === key
            return (
              <label
                key={key}
                className={
                  'flex items-baseline gap-2 rounded-lg border p-3 text-sm ' +
                  (selected ? 'border-primary bg-primary/5' : 'border-border')
                }
              >
                <input
                  type={multi ? 'checkbox' : 'radio'}
                  name={'exam-' + item.entry_id}
                  checked={selected}
                  onChange={() =>
                    change?.({
                      answer: multi
                        ? choices
                            .filter(([k]) =>
                              k === key ? !selected : answer.split(',').includes(k)
                            )
                            .map(([k]) => k)
                            .join(',')
                        : key,
                    })
                  }
                />
                <span className="font-semibold">{key}</span>
                {!originalPdf && <div className="min-w-0">{markdown(text)}</div>}
              </label>
            )
          })
        ) : change ? (
          <>
            <textarea
              aria-label={t('Your answer')}
              rows={5}
              maxLength={20000}
              className="w-full rounded-lg border border-border bg-background p-3 text-sm"
              value={answer}
              onChange={e => change({ answer: e.target.value }, true)}
              onPaste={e => {
                if (!e.clipboardData.files.length) return
                e.preventDefault()
                void attach(Array.from(e.clipboardData.files))
              }}
            />
            <input
              ref={fileInput}
              type="file"
              accept="image/png,image/jpeg,image/webp"
              multiple
              hidden
              aria-label={t('Attach handwritten work')}
              onChange={event => {
                void attach(Array.from(event.target.files ?? []))
                event.target.value = ''
              }}
            />
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                className={BUTTON}
                disabled={images.length >= IMAGE_LIMIT}
                onClick={() => fileInput.current?.click()}
              >
                <ImagePlus size={16} /> {t('Attach handwritten work')}
              </button>
              <span className="text-xs text-muted-foreground">
                {images.length} / {IMAGE_LIMIT} · {IMAGE_SIZE}
              </span>
            </div>
            {error && (
              <p role="alert" className="text-sm text-destructive">
                {error}
              </p>
            )}
          </>
        ) : answer ? (
          markdown(answer)
        ) : (
          !images.length && t('exam.unanswered')
        )}
        {images.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {images.map((image, i) => (
              <div
                key={image.id ?? i}
                className="relative overflow-hidden rounded-lg border border-border"
              >
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src={'data:' + image.mime_type + ';base64,' + image.base64}
                  alt={image.filename}
                  className={
                    change ? 'h-24 w-24 object-cover' : 'max-h-96 max-w-full object-contain'
                  }
                />
                {change && (
                  <button
                    aria-label={t('Remove image')}
                    className="absolute right-1 top-1 rounded-full bg-black/70 p-1 text-white"
                    onClick={() => change({ answer_images: images.filter((_, j) => j !== i) })}
                  >
                    <X size={14} />
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
      </fieldset>
      {!change && item.result && (
        <div className="space-y-2 rounded-lg bg-muted/50 p-3 text-sm">
          <h3 className="font-medium">{t('Reference Answer')}</h3>
          {markdown(
            item.result.correct_answer ||
              t('No reference answer was saved. Use the original source to check your work.')
          )}
          {item.result.explanation && markdown(item.result.explanation)}
          {item.result.feedback && markdown(item.result.feedback)}
          <div className="flex flex-wrap gap-2">
            {item.result.error_causes.map(cause => (
              <span className="rounded bg-amber-500/10 px-2 py-1" key={cause}>
                {t(ERROR_CAUSE_LABELS[cause])}
              </span>
            ))}
          </div>
        </div>
      )}
    </>
  )
}

function missed(item: PracticeExamQuestion) {
  return item.result?.verdict === 'partial' || item.result?.verdict === 'incorrect'
}

function ExamCauses({ mistakes }: { mistakes: PracticeExamQuestion[] }) {
  const { t } = useTranslation()
  if (!mistakes.length) return null
  const counts = new Map<string, number>()
  for (const question of mistakes) {
    const labels = question.result?.error_causes.map(cause => ERROR_CAUSE_LABELS[cause]) ?? []
    for (const key of labels.length ? labels : ['exam.noCause']) {
      counts.set(key, (counts.get(key) ?? 0) + 1)
    }
  }
  return (
    <section aria-labelledby="exam-causes" className="rounded-xl border border-border bg-card p-4">
      <h2 id="exam-causes" className="mb-3 text-sm font-semibold">{t('exam.causes')}</h2>
      <ul className="space-y-2">
        {Array.from(counts).sort((a, b) => b[1] - a[1]).map(([key, count]) => (
          <li key={key} className="grid grid-cols-[minmax(0,1fr)_2fr_auto] items-center gap-3 text-sm">
            <span className="break-words">{t(key)}</span>
            <div className="h-2 overflow-hidden rounded-full bg-muted" aria-hidden>
              <div
                className={key === 'exam.noCause' ? 'h-full bg-muted-foreground/50' : 'h-full bg-primary'}
                style={{ width: (count / mistakes.length) * 100 + '%' }}
              />
            </div>
            <span className="tabular-nums">{count} / {mistakes.length}</span>
          </li>
        ))}
      </ul>
    </section>
  )
}

function ExamReport({ exam, workspaceId, onResult }: ExamProps) {
  const { t, i18n } = useTranslation()
  const [excluded, setExcluded] = useState<number[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [imported, setImported] = useState('')
  const [batch, setBatch] = useState<'idle' | 'grading' | 'done'>('idle')
  const mistakes = exam.items.filter(missed)
  const selected = mistakes.map(row => row.entry_id).filter(id => !excluded.includes(id))
  const pending = exam.items.filter(row => row.result?.earned_points == null).length
  const earned = exam.items.reduce((sum, row) => sum + (row.result?.earned_points ?? 0), 0)
  const total = exam.items.reduce((sum, row) => sum + row.points, 0)

  async function gradeAll() {
    setBusy(true)
    setBatch('grading')
    setError('')
    try {
      const language = i18n.resolvedLanguage ?? i18n.language
      onResult(await gradePendingExam(exam.id, language, workspaceId))
      setBatch('done')
    } catch (err) {
      setError(message(err))
      setBatch('idle')
    } finally {
      setBusy(false)
    }
  }

  async function add() {
    setBusy(true)
    setError('')
    setImported('')
    try {
      const result = await addExamMistakes(exam.id, selected, workspaceId)
      setImported(t('exam.imported', result))
      setExcluded(prev => [...prev, ...selected])
    } catch (err) {
      setError(message(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="space-y-4">
      {exam.submitted_at !== null && exam.submitted_at >= exam.deadline_at && (
        <p className="text-sm text-muted-foreground">{t('exam.timeout')}</p>
      )}
      <div className="flex flex-wrap items-center gap-3 rounded-xl border border-border bg-card p-4 text-sm">
        <h2 className="mr-auto text-lg font-semibold">
          {t('exam.score', {
            earned: earned.toLocaleString(i18n.language),
            total: total.toLocaleString(i18n.language),
          })}
        </h2>
        <span>
          {t('exam.pending')} · {pending}
        </span>
        <span>
          {t('exam.mistakes')} · {mistakes.length}
        </span>
        {pending > 0 && (
          <button className={BUTTON} disabled={busy} onClick={() => void gradeAll()}>
            {batch === 'grading' ? t('Loading…') : t('exam.gradeAll', { total: pending })}
          </button>
        )}
        {mistakes.length > 0 && (
          <button
            className={PRIMARY}
            disabled={!selected.length || busy}
            onClick={() => void add()}
          >
            {t('exam.import', { total: selected.length })}
          </button>
        )}
      </div>
      {batch === 'done' && pending > 0 && (
        <p role="status" className="text-sm">{t('exam.gradeRemaining', { total: pending })}</p>
      )}
      <ExamCauses mistakes={mistakes} />
      {imported && (
        <p role="status" className="text-sm">
          {imported}
        </p>
      )}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {exam.items.map((item, i) => {
        const grade = item.result?.earned_points
        const verdict = item.result?.verdict
        const title = t('paper.question', { number: i + 1 })
        return (
          <article
            key={item.entry_id}
            className="space-y-4 rounded-xl border border-border bg-card p-4 sm:p-6"
          >
            <div className="flex flex-wrap items-center gap-3">
              <h2 className="mr-auto inline-flex items-center gap-2 font-semibold">
                {title}{' '}
                {item.flagged && (
                  <Flag size={14} aria-label={t('exam.flag')} className="text-amber-600" />
                )}
              </h2>
              <span className="text-sm font-medium">
                {t(
                  verdict === 'correct'
                    ? 'Correct'
                    : verdict === 'partial'
                      ? 'Partially correct'
                      : verdict === 'incorrect'
                        ? 'Incorrect'
                        : 'exam.pending'
                )}{' '}
                · {grade ?? '—'} / {item.points}
              </span>
              {missed(item) && (
                <label className="flex items-center gap-1.5 text-sm">
                  <input
                    type="checkbox"
                    disabled={busy}
                    checked={selected.includes(item.entry_id)}
                    aria-label={t('Select mistakes') + ' · ' + title}
                    onChange={event =>
                      setExcluded(
                        event.target.checked
                          ? excluded.filter(id => id !== item.entry_id)
                          : [...excluded, item.entry_id]
                      )
                    }
                  />
                  {t('Select mistakes')}
                </label>
              )}
            </div>
            <ExamQuestion item={item} workspaceId={workspaceId} disabled />
            {grade == null && (
              <GradeQuestion
                item={item}
                busy={busy}
                setBusy={setBusy}
                exam={exam}
                workspaceId={workspaceId}
                onResult={onResult}
              />
            )}
          </article>
        )
      })}
    </section>
  )
}

function GradeQuestion({
  item,
  busy,
  setBusy,
  exam,
  workspaceId,
  onResult,
}: ExamProps & {
  item: PracticeExamQuestion
  busy: boolean
  setBusy: (busy: boolean) => void
}) {
  const { t, i18n } = useTranslation()
  const pending = item.result?.part_results?.flatMap((part, index) =>
    part.earned_points == null ? [{ number: index + 1, points: part.points }] : []
  )
  const fields = pending?.length ? pending : [{ number: 0, points: item.points }]
  const [values, setValues] = useState<string[]>(() => fields.map(() => ''))
  const [error, setError] = useState('')
  const valid = fields.every(({ points }, i) => values[i] !== '' && Number(values[i]) >= 0 && Number(values[i]) <= points)
  async function grade(points: number | number[] | null) {
    setBusy(true)
    setError('')
    try {
      const language = i18n.resolvedLanguage ?? i18n.language
      onResult(await gradeExamQuestion(exam.id, item.entry_id, points, language, workspaceId))
    } catch (err) {
      setError(message(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      {fields.map(({ number, points }, i) => (
        <label key={number}>
          {number > 0 && t('Part {{number}}', { number }) + ' · '}
          {t('exam.self')}
          <input
            type="number"
            min={0}
            max={points}
            step="any"
            value={values[i]}
            onChange={e => setValues(values.map((v, index) => index === i ? e.target.value : v))}
            className="ml-2 w-20 rounded-lg border border-border bg-background p-2"
            disabled={busy}
          />
        </label>
      ))}
      <button
        className={BUTTON}
        disabled={busy || !valid}
        onClick={() => void grade(pending?.length ? values.map(Number) : Number(values[0]))}
      >
        {t('Save')}
      </button>
      <button className={BUTTON} disabled={busy} onClick={() => void grade(null)}>
        {t('exam.ai')}
      </button>
      {busy && <span role="status">{t('Saving…')}</span>}
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
    </div>
  )
}
