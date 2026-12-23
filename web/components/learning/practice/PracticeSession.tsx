'use client'

import Markdown from '@/components/common/MarkdownRenderer'
import { displayPracticeAnswer, hasOriginalPdfQuestion, practiceMarkdown } from '@/lib/practice-content'
import { questionImportSourceUrl } from '@/lib/question-bank-pdf-api'
import { NotebookAnswerImages } from '@/components/space/question-bank/NotebookAnswerImages'
import { ERROR_CAUSE_LABELS, VARIANT_TIER_LABELS, type ErrorCause } from '@/lib/notebook-api'
import {
  readFileAsBase64,
  startQuizJudge,
  type QuizJudgeHandle,
} from '@/lib/quiz-judge'
import { randomUuid } from '@/lib/random-uuid'
import { useEffect, useRef, useState, type ChangeEvent, type ClipboardEvent } from 'react'
import QuestionParts from './QuestionParts'
import { useTranslation } from 'react-i18next'
import {
  ArrowLeft,
  CheckCircle2,
  ExternalLink,
  GitBranch,
  ImagePlus,
  Lightbulb,
  Loader2,
  Sparkles,
  X,
} from 'lucide-react'
import {
  evaluatePracticeAnswer,
  getPracticeHints,
  getPracticeQuestion,
  PracticeRequestError,
  savePracticeReview,
  type PracticeHints,
  type PracticeQuestion,
  type PracticeRef,
  type PracticeRating,
  type PartResult,
  type PracticeVerdict,
  type UnmasteredVariantCandidate,
} from '@/lib/practice-api'

const RATINGS: { value: PracticeRating; label: string; description: string }[] = [
  { value: 'again', label: 'Again', description: 'Practice again this round' },
  { value: 'hard', label: 'Hard', description: 'I needed a hint' },
  { value: 'good', label: 'Mastered', description: 'Review in a few days' },
  { value: 'easy', label: 'Easy', description: 'I knew it confidently' },
]

interface DraftImage {
  id: string
  base64: string
  mime_type: string
  filename: string
  previewUrl: string
}

export function PracticeSession({
  ids,
  questions,
  onClose,
  backLabel,
}: {
  ids?: number[]
  questions?: PracticeRef[]
  onClose: () => void
  backLabel?: string
}) {
  const [queue, setQueue] = useState<PracticeRef[]>(
    () => questions ?? (ids ?? []).map(id => ({ id }))
  )
  const [total, setTotal] = useState(queue.length)
  const [skipped, setSkipped] = useState(0)
  const { t } = useTranslation()
  const [index, setIndex] = useState(0)
  const [saved, setSaved] = useState(0)
  const [saving, setSaving] = useState(false)
  const [transferNotice, setTransferNotice] = useState('')
  const [nextDue, setNextDue] = useState<number | null>(null)
  const dueDates = useRef(new Map<string, number>())
  const complete = index >= queue.length

  return (
    <section className="mx-auto max-w-3xl">
      <div className="mb-5 flex items-center justify-between gap-3">
        <button
          type="button"
          onClick={onClose}
          disabled={saving}
          className="inline-flex items-center gap-2 text-sm text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft size={15} />
          {backLabel ?? t('Back to practice')}
        </button>
        <p className="text-xs text-muted-foreground" aria-live="polite">
          {t('{{count}} remaining', { count: Math.max(0, total - saved - skipped) })}
        </p>
      </div>
      <progress
        max={total || 1}
        value={saved}
        aria-label={t('Practice progress')}
        className="mb-6 h-1.5 w-full accent-primary"
      />
      {transferNotice && (
        <p role="status" className="mb-4 rounded-xl border border-border bg-muted/40 p-3 text-sm">
          {transferNotice}
        </p>
      )}
      {complete ? (
        <div className="rounded-2xl border border-border bg-card px-6 py-12 text-center">
          <CheckCircle2 className="mx-auto mb-4 text-emerald-600" size={32} />
          <h2 className="font-serif text-2xl font-semibold">{t('Practice complete')}</h2>
          <p className="mt-3 text-sm text-muted-foreground">
            {t('{{count}} reviews saved. Your next review dates have been updated.', {
              count: saved,
            })}
          </p>
          {skipped > 0 && (
            <p className="mt-2 text-sm text-muted-foreground">
              {t('{{count}} skipped questions remain due.', { count: skipped })}
            </p>
          )}
          {nextDue && (
            <p className="mt-2 text-xs text-muted-foreground">
              {t('Next review: {{date}}', { date: new Date(nextDue * 1000).toLocaleDateString() })}
            </p>
          )}
          <button
            type="button"
            onClick={onClose}
            className="mt-6 rounded-xl bg-primary px-5 py-2.5 text-sm text-primary-foreground"
          >
            {backLabel ?? t('Back to practice')}
          </button>
        </div>
      ) : (
        <PracticeTurn
          key={`${index}:${queue[index].content_workspace_id}:${queue[index].id}`}
          id={queue[index].id}
          workspaceId={queue[index].content_workspace_id}
          existingQueueIds={queue
            .filter(item => item.content_workspace_id === queue[index].content_workspace_id)
            .map(item => item.id)}
          onBusy={setSaving}
          onTransfer={setTransferNotice}
          onAppendVariant={variantId => {
            const workspace = queue[index].content_workspace_id
            if (queue.some((item, pos) =>
              pos > index && item.id === variantId && item.content_workspace_id === workspace
            )) return
            setTotal(prev => prev + 1)
            setQueue(current => [...current, { id: variantId, content_workspace_id: workspace }])
          }}
          onSaved={(due, rating) => {
            if (rating === 'again') {
              setQueue(current => [...current, current[index]])
            } else {
              setSaved(value => value + 1)
            }
            if (due !== null) {
              dueDates.current.set(
                JSON.stringify([queue[index].content_workspace_id, queue[index].id]),
                due
              )
              setNextDue(Math.min(...dueDates.current.values()))
            }
            setIndex(value => value + 1)
          }}
          onSkip={() => {
            setTransferNotice('')
            setSkipped(value => value + 1)
            setIndex(value => value + 1)
          }}
        />
      )}
    </section>
  )
}

function PracticeTurn({
  id,
  workspaceId,
  existingQueueIds,
  onTransfer,
  onSaved,
  onAppendVariant,
  onSkip,
  onBusy,
}: {
  id: number
  workspaceId?: string
  existingQueueIds: number[]
  onTransfer: (message: string) => void
  onSaved: (due: number | null, rating: PracticeRating) => void
  onAppendVariant: (variantId: number) => void
  onSkip: () => void
  onBusy: (busy: boolean) => void
}) {
  const { t, i18n } = useTranslation()
  const language: 'zh' | 'en' = (i18n.resolvedLanguage ?? i18n.language ?? '').startsWith('zh')
    ? 'zh'
    : 'en'

  const [question, setQuestion] = useState<PracticeQuestion | null>(null)
  const [answer, setAnswer] = useState('')
  const [draftImages, setDraftImages] = useState<DraftImage[]>([])
  const [revealed, setRevealed] = useState(false)
  const [partResults, setPartResults] = useState<PartResult[]>([])
  const [verdict, setVerdict] = useState<PracticeVerdict | null>(null)
  const [judging, setJudging] = useState(false)
  const [aiJudgment, setAiJudgment] = useState('')
  const [diagnosedCauses, setDiagnosedCauses] = useState<ErrorCause[]>([])

  const [hints, setHints] = useState<PracticeHints | null>(null)
  const [hintsUsed, setHintsUsed] = useState(0)
  const [hintLoading, setHintLoading] = useState(false)
  const [hintError, setHintError] = useState('')

  const [transferCandidate, setTransferCandidate] = useState<{
    due: number | null
    rating: PracticeRating
    variant: UnmasteredVariantCandidate
    required?: boolean
  } | null>(null)

  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState(false)
  const [reload, setReload] = useState(0)

  const pending = useRef(false)
  const judgeHandle = useRef<QuizJudgeHandle | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const submission = useRef<{
    request_id: string
    version: number
    rating: PracticeRating
    answer: string
    self_report?: boolean
    hints_used?: number
    verdict?: PracticeVerdict | null
    ai_judgment?: string
    error_causes?: ErrorCause[]
    answer_images?: { id: string; base64: string; filename: string; mime_type: string }[]
  } | null>(null)

  useEffect(() => {
    let active = true
    void getPracticeQuestion(id, workspaceId)
      .then(result => {
        if (active) setQuestion(result)
      })
      .catch(err => {
        if (active) setError(String(err.message || err))
      })
    return () => {
      active = false
      judgeHandle.current?.close()
    }
  }, [id, reload, workspaceId])

  useEffect(() => {
    return () => {
      draftImages.forEach(img => URL.revokeObjectURL(img.previewUrl))
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  async function addFiles(files: FileList | File[]) {
    const selected = Array.from(files).filter(f => f.type.startsWith('image/')).slice(0, 4 - draftImages.length)
    if (!selected.length) return
    try {
      const converted = await Promise.all(
        selected.map(async file => {
          const encoded = await readFileAsBase64(file)
          return {
            id: randomUuid().slice(0, 12),
            base64: encoded.base64,
            mime_type: encoded.mime,
            filename: encoded.name,
            previewUrl: URL.createObjectURL(file),
          }
        })
      )
      setDraftImages(prev => [...prev, ...converted].slice(0, 4))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }

  function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    if (event.target.files?.length) {
      void addFiles(event.target.files)
      event.target.value = ''
    }
  }

  function handlePaste(event: ClipboardEvent<HTMLTextAreaElement>) {
    const imageFiles = Array.from(event.clipboardData?.files ?? []).filter(file =>
      file.type.startsWith('image/')
    )
    if (imageFiles.length > 0) {
      void addFiles(imageFiles)
    }
  }

  function removeDraftImage(imgId: string) {
    setDraftImages(prev => {
      const target = prev.find(item => item.id === imgId)
      if (target) URL.revokeObjectURL(target.previewUrl)
      return prev.filter(item => item.id !== imgId)
    })
  }

  async function requestHint() {
    if (hintLoading || !question || hintsUsed >= 2) return
    setHintError('')
    if (hints) {
      setHintsUsed(2)
      return
    }
    setHintLoading(true)
    try {
      const generated = await getPracticeHints(id, language, workspaceId)
      setHints(generated)
      setHintsUsed(1)
    } catch (err) {
      setHintError(err instanceof Error ? err.message : String(err))
    } finally {
      setHintLoading(false)
    }
  }

  function skipAiJudge() {
    judgeHandle.current?.close()
    judgeHandle.current = null
    setJudging(false)
  }

  async function reveal() {
    if (pending.current || !question) return
    pending.current = true
    setBusy(true)
    onBusy(true)
    setError('')
    try {
      const evaluation = await evaluatePracticeAnswer(id, answer, workspaceId)
      const resolvedVerdict: PracticeVerdict | null =
        evaluation.verdict ??
        (evaluation.correct === null ? null : evaluation.correct ? 'correct' : 'incorrect')
      setVerdict(resolvedVerdict)
      setPartResults(evaluation.part_results ?? [])
      setRevealed(true)

      const entry = question.entry
      const hasSubmission = Boolean(answer.trim() || draftImages.length > 0)
      if (resolvedVerdict === null && hasSubmission && entry) {
        setJudging(true)
        setAiJudgment('')
        setDiagnosedCauses([])
        judgeHandle.current = startQuizJudge(
          {
            question: entry.question,
            question_type: entry.question_type || 'short_answer',
            options: Object.keys(entry.options || {}).length ? entry.options : null,
            correct_answer: entry.correct_answer || '',
            explanation: entry.explanation || '',
            user_answer: displayPracticeAnswer(answer, entry.parts?.length),
            user_answer_images: draftImages.map(img => ({
              base64: img.base64,
              url: null,
              filename: img.filename,
              mime_type: img.mime_type,
            })),
            language: i18n.resolvedLanguage ?? language,
          },
          {
            onChunk: chunk => setAiJudgment(prev => prev + chunk),
            onVerdict: (v, causes) => {
              setVerdict(v.result === 'ungraded' ? null : v.result)
              setDiagnosedCauses(causes ?? [])
            },
            onDone: () => setJudging(false),
            onError: () => {
              // Fall back gracefully to self-assessment when AI Judge is unavailable.
              setJudging(false)
            },
          }
        )
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      pending.current = false
      setBusy(false)
      onBusy(false)
    }
  }

  async function rate(rating: PracticeRating, selfReport = false) {
    if (pending.current || !question || conflict) return
    judgeHandle.current?.close()
    setJudging(false)
    pending.current = true
    setBusy(true)
    onBusy(true)
    setError('')
    // Retrying a lost response must reuse its ID and exact payload.
    if (!submission.current || submission.current.rating !== rating) {
      submission.current = {
        request_id: randomUuid(),
        version: question.state.version,
        rating,
        answer,
        self_report: selfReport,
        hints_used: hintsUsed,
        verdict: selfReport ? null : verdict,
        ai_judgment: aiJudgment.trim() || undefined,
        error_causes: diagnosedCauses.length ? diagnosedCauses : undefined,
        answer_images: draftImages.length
          ? draftImages.map(img => ({
              id: img.id,
              base64: img.base64,
              filename: img.filename,
              mime_type: img.mime_type,
            }))
          : undefined,
      }
    }
    try {
      const result = await savePracticeReview(id, submission.current, workspaceId)
      onTransfer('')
      if (result.transfer === 'pending' && result.verification_variant) {
        setTransferCandidate({
          due: result.due_at,
          rating: result.rating,
          variant: result.verification_variant,
          required: true,
        })
        return
      }
      if (result.transfer) {
        const message = {
          passed: t('Variant passed. The original question is now resolved.'),
          failed: t('Variant check incomplete. The original question still needs review.'),
          retry_parent: t('First solve the original question without hints and rate it Mastered or Easy.'),
          no_variant: t('No linked variant yet. Create one in the question bank to finish verification.'),
          pending: t('Variant check required'),
        }
        onTransfer(message[result.transfer])
        onSaved(result.due_at, result.rating)
        return
      }
      const candidates = (result.unmastered_variants ?? []).filter(
        item => !existingQueueIds.includes(item.id)
      )
      if (candidates.length > 0 && rating !== 'again') {
        setTransferCandidate({
          due: result.due_at,
          rating: result.rating,
          variant: candidates[0],
        })
        return
      }
      onSaved(result.due_at, result.rating)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      if (err instanceof PracticeRequestError && err.status === 409) setConflict(true)
    } finally {
      pending.current = false
      setBusy(false)
      onBusy(false)
    }
  }

  function reset() {
    judgeHandle.current?.close()
    setQuestion(null)
    setAnswer('')
    draftImages.forEach(img => URL.revokeObjectURL(img.previewUrl))
    setDraftImages([])
    setRevealed(false)
    setVerdict(null)
    setPartResults([])
    setJudging(false)
    setAiJudgment('')
    setDiagnosedCauses([])
    setHints(null)
    setHintsUsed(0)
    setHintError('')
    setTransferCandidate(null)
    setError('')
    setConflict(false)
    submission.current = null
    setReload(value => value + 1)
  }

  const entry = question?.entry
  const multi =
    entry?.question_type === 'multi_choice' || entry?.question_type === 'multiple_select'
  const choices = Object.entries(entry?.options || {})
  const originalPdf = hasOriginalPdfQuestion(entry?.question ?? '')
  const sources = entry?.pdf_sources ?? []
  const cappedAtHard = hintsUsed > 0 || verdict === 'partial'

  if (transferCandidate) {
    const { variant, due, rating, required } = transferCandidate
    return (
      <div className="rounded-2xl border border-indigo-300/60 bg-card p-6 sm:p-8 dark:border-indigo-900/60">
        <div className="flex items-start gap-3">
          <div className="rounded-xl bg-indigo-500/10 p-2.5 text-indigo-600 dark:text-indigo-400">
            <GitBranch size={20} />
          </div>
          <div className="min-w-0 flex-1">
            <h3 className="text-base font-semibold">
              {required ? t('Variant check required') : t('Verify transfer with a linked variant?')}
            </h3>
            <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
              {required
                ? t('Solve a linked variant without hints and rate it Mastered or Easy to resolve the original question.')
                : t('You solved the mother question. Add 1 unmastered variant to the end of this session to confirm real transfer.')}
            </p>
            <div className="mt-3 rounded-xl border border-border bg-muted/30 p-3 text-xs">
              <span className="rounded bg-indigo-500/10 px-1.5 py-0.5 font-medium text-indigo-700 dark:text-indigo-300">
                {t(VARIANT_TIER_LABELS[variant.variant_tier] || variant.variant_tier || 'Variant')}
              </span>
              {variant.difficulty && (
                <span className="ml-2 uppercase text-muted-foreground">{variant.difficulty}</span>
              )}
              <p className="mt-1.5 line-clamp-2 text-foreground">{variant.question_preview}</p>
            </div>
            <div className="mt-4 flex flex-wrap items-center gap-2.5">
              <button
                type="button"
                onClick={() => {
                  onAppendVariant(variant.id)
                  onSaved(due, rating)
                }}
                className="rounded-xl bg-primary px-4 py-2 text-sm font-medium text-primary-foreground"
              >
                {t('Add variant to this round')}
              </button>
              <button
                type="button"
                onClick={() => onSaved(due, rating)}
                className="rounded-xl border border-border px-4 py-2 text-sm hover:bg-muted"
              >
                {t('Next question')}
              </button>
            </div>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="rounded-2xl border border-border bg-card p-5 sm:p-8">
      {error && (
        <div role="alert" className="mb-4 rounded-lg bg-destructive/5 p-3 text-sm text-destructive">
          <p>{error}</p>
          {(conflict || !entry) && (
            <button type="button" onClick={reset} className="mt-2 underline">
              {t('Reload question')}
            </button>
          )}
        </div>
      )}
      {!entry ? (
        <p role="status" className="py-8 text-sm text-muted-foreground">
          {t('Loading…')}
        </p>
      ) : (
        <>
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
            <div className="flex flex-wrap items-center gap-2">
              {!sources.length && <span>{entry.material_title || t('Practice')}</span>}
              {(entry.lineage_relation === 'variant' || entry.parent_entry_id) && (
                <span className="inline-flex items-center gap-1 rounded-full bg-indigo-500/10 px-2 py-0.5 font-medium text-indigo-700 dark:text-indigo-300">
                  <GitBranch size={11} />
                  {t(VARIANT_TIER_LABELS[entry.variant_tier || ''] || entry.variant_tier || 'Variant')}
                </span>
              )}
              {entry.categories?.map(tag => (
                <span key={tag.id} className="rounded-full bg-muted px-2 py-1">
                  {tag.name}
                </span>
              ))}
            </div>
            {!revealed && (
              <button
                type="button"
                disabled={hintLoading || hintsUsed >= 2}
                onClick={() => void requestHint()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-amber-300/70 bg-amber-50/50 px-2.5 py-1 text-xs font-medium text-amber-800 transition hover:bg-amber-100/60 disabled:opacity-50 dark:border-amber-900/50 dark:bg-amber-950/30 dark:text-amber-300"
              >
                {hintLoading ? (
                  <Loader2 size={12} className="animate-spin" />
                ) : (
                  <Lightbulb size={12} />
                )}
                {hintsUsed === 0
                  ? t('Get a hint (0/2)')
                  : hintsUsed === 1
                    ? t('Show step-2 hint (1/2)')
                    : t('All hints shown (2/2)')}
              </button>
            )}
          </div>

          <div className="text-base leading-relaxed">
            <Markdown
              learningTextSize={16}
              content={practiceMarkdown(entry.shared_stem || entry.question, workspaceId)}
              allowHtml={false}
              className="[overflow-wrap:anywhere] [&_pre]:max-w-full [&_pre]:overflow-x-auto"
            />
          </div>

          {hintError && (
            <p role="alert" className="mt-2 text-xs text-destructive">
              {hintError}
            </p>
          )}
          {hintsUsed > 0 && hints && (
            <div className="mt-4 space-y-2 rounded-xl border border-amber-200/70 bg-amber-50/40 p-3.5 text-sm dark:border-amber-900/50 dark:bg-amber-950/20">
              <div>
                <span className="text-xs font-semibold text-amber-800 dark:text-amber-300">
                  {t('Hint 1 · Entry point')}
                </span>
                <div className="mt-1 text-xs leading-relaxed text-foreground">
                  <Markdown learningTextSize={15} content={hints.hint_1} allowHtml={false} enableMath />
                </div>
              </div>
              {hintsUsed >= 2 && (
                <div className="border-t border-amber-200/60 pt-2 dark:border-amber-900/40">
                  <span className="text-xs font-semibold text-amber-800 dark:text-amber-300">
                    {t('Hint 2 · Key formula / first step')}
                  </span>
                  <div className="mt-1 text-xs leading-relaxed text-foreground">
                    <Markdown learningTextSize={15} content={hints.hint_2} allowHtml={false} enableMath />
                  </div>
                </div>
              )}
              <p className="text-[11px] text-amber-700/80 dark:text-amber-300/80">
                {t('Using hints caps this round’s rating at Hard so the question returns sooner.')}
              </p>
            </div>
          )}

          {multi && (
            <p className="mt-3 text-xs text-muted-foreground">{t('Select all correct answers')}</p>
          )}
          {entry.parts?.length ? (
            <QuestionParts parts={entry.parts} answer={answer} onChange={setAnswer}
              disabled={revealed || busy} results={partResults}
              renderContent={text => (
                <Markdown content={practiceMarkdown(text, workspaceId)} allowHtml={false} learningTextSize={16} />
              )} />
          ) : choices.length > 0 ? (
            <fieldset
              disabled={revealed || busy}
              className={originalPdf ? 'mt-4 flex flex-wrap gap-2' : 'mt-6 grid gap-2'}
            >
              <legend className="sr-only">{t('Your answer')}</legend>
              {choices.map(([key, text]) => {
                const selected = multi ? answer.split(',').includes(key) : answer === key
                return (
                  <label
                    key={key}
                    className={`flex cursor-pointer items-start gap-3 rounded-xl border p-3 text-sm ${
                      selected ? 'border-primary bg-primary/5' : 'border-border hover:bg-muted/40'
                    }`}
                  >
                    <input
                      type={multi ? 'checkbox' : 'radio'}
                      name={`practice-${id}`}
                      checked={selected}
                      value={key}
                      onChange={() =>
                        setAnswer(
                          multi
                            ? (selected
                                ? answer.split(',').filter(value => value !== key)
                                : [...answer.split(',').filter(Boolean), key]
                              )
                                .sort()
                                .join(',')
                            : key
                        )
                      }
                      className="mt-1 accent-primary"
                    />
                    <span className="font-semibold">{key}</span>
                    {!originalPdf && (
                      <div className="min-w-0">
                        <Markdown
                          learningTextSize={16}
                          content={practiceMarkdown(text)}
                          allowHtml={false}
                        />
                      </div>
                    )}
                  </label>
                )
              })}
            </fieldset>
          ) : (
            <div className="mt-6 space-y-2.5">
              <label className="block text-sm font-medium">
                {t('Your answer')}
                <textarea
                  value={answer}
                  onChange={event => setAnswer(event.target.value)}
                  onPaste={handlePaste}
                  disabled={revealed || busy}
                  maxLength={20000}
                  rows={5}
                  placeholder={t(
                    'Type your answer (LaTeX supported) or paste/upload a photo of your handwritten work.'
                  )}
                  className="mt-2 block w-full resize-y rounded-xl border border-border bg-background p-3 font-normal outline-none focus:border-primary"
                />
              </label>

              {!revealed && (
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept="image/*"
                    multiple
                    onChange={handleFileChange}
                    className="hidden"
                  />
                  <button
                    type="button"
                    disabled={busy || draftImages.length >= 4}
                    onClick={() => fileInputRef.current?.click()}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1.5 text-xs text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40"
                  >
                    <ImagePlus size={14} />
                    {t('Attach handwritten work')}
                  </button>
                  {draftImages.length > 0 && (
                    <span className="text-xs text-muted-foreground">
                      {draftImages.length} / 4
                    </span>
                  )}
                </div>
              )}

              {draftImages.length > 0 && (
                <div className="flex flex-wrap gap-2">
                  {draftImages.map(img => (
                    <div
                      key={img.id}
                      className="relative h-20 w-20 overflow-hidden rounded-lg border border-border bg-muted/30"
                    >
                      {/* eslint-disable-next-line @next/next/no-img-element */}
                      <img
                        src={img.previewUrl}
                        alt={img.filename}
                        className="h-full w-full object-cover"
                      />
                      {!revealed && (
                        <button
                          type="button"
                          aria-label={t('Remove image')}
                          onClick={() => removeDraftImage(img.id)}
                          className="absolute right-1 top-1 rounded-full bg-black/65 p-0.5 text-white hover:bg-black/85"
                        >
                          <X size={12} />
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {!revealed ? (
            <div className="mt-5 flex flex-wrap items-center gap-3">
              <button
                type="button"
                disabled={busy}
                onClick={() => void reveal()}
                className="rounded-xl bg-primary px-4 py-2.5 text-sm text-primary-foreground disabled:opacity-50"
              >
                {busy ? t('Checking…') : t('Check and reveal answer')}
              </button>
              {hintsUsed === 0 && (
                <button
                  type="button"
                  disabled={busy || conflict}
                  onClick={() => void rate('good', true)}
                  className="rounded-xl border border-border px-4 py-2.5 text-sm hover:bg-muted"
                >
                  {t('I have mastered this')}
                </button>
              )}
              <button
                type="button"
                onClick={onSkip}
                disabled={busy}
                className="text-sm text-muted-foreground hover:underline"
              >
                {t('Skip for now')}
              </button>
            </div>
          ) : (
            <div className="mt-6 space-y-5">
              <div className="rounded-xl bg-muted/50 p-4">
                <p className="mb-3 text-sm font-semibold">
                  {verdict === null
                    ? t('Compare your answer with the reference')
                    : verdict === 'correct'
                      ? hintsUsed > 0
                        ? t('Correct (with hints)')
                        : t('Correct')
                      : verdict === 'partial'
                        ? t('Partially correct')
                        : t('Needs another try')}
                </p>

                {(judging || aiJudgment) && (
                  <div className="mb-4 rounded-xl border border-primary/25 bg-background p-3.5 text-sm">
                    <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                      <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-primary">
                        {judging ? (
                          <Loader2 size={13} className="animate-spin" />
                        ) : (
                          <Sparkles size={13} />
                        )}
                        {judging ? t('AI Tutor is grading your work…') : t('AI Judge Feedback')}
                      </span>
                      {judging && (
                        <button
                          type="button"
                          onClick={skipAiJudge}
                          className="text-xs text-muted-foreground underline hover:text-foreground"
                        >
                          {t('Skip AI grading · Self-rate')}
                        </button>
                      )}
                    </div>
                    {aiJudgment && (
                      <Markdown
                        learningTextSize={15}
                        content={aiJudgment}
                        allowHtml={false}
                        enableMath
                      />
                    )}
                    {diagnosedCauses.length > 0 && (
                      <div className="mt-2 flex flex-wrap gap-1.5">
                        {diagnosedCauses.map(cause => (
                          <span
                            key={cause}
                            className="rounded-md bg-amber-500/10 px-2 py-0.5 text-[11px] font-medium text-amber-800 dark:text-amber-300"
                          >
                            {t(ERROR_CAUSE_LABELS[cause])}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                <div className="grid gap-4 text-sm md:grid-cols-3">
                  <div>
                    <h3 className="mb-1 font-medium">{t('This attempt')}</h3>
                    <Markdown learningTextSize={16} content={displayPracticeAnswer(answer, entry.parts?.length) || '—'} allowHtml={false} />
                  </div>
                  <div>
                    <h3 className="mb-1 font-medium">{t('Previous answer')}</h3>
                    <Markdown
                      learningTextSize={16}
                      content={displayPracticeAnswer(entry.user_answer, entry.parts?.length) || '—'}
                      allowHtml={false}
                    />
                    <NotebookAnswerImages
                      images={entry.user_answer_images}
                      workspaceId={workspaceId}
                    />
                  </div>
                  <div>
                    <h3 className="mb-1 font-medium">{t('Reference Answer')}</h3>
                    <Markdown
                      learningTextSize={16}
                      content={
                        (entry.correct_answer &&
                          practiceMarkdown(entry.correct_answer, workspaceId)) ||
                        t(
                          'No reference answer was saved. Use the original source to check your work.'
                        )
                      }
                    />
                    {entry.explanation && (
                      <div className="mt-3 border-t border-border pt-3">
                        <Markdown
                          learningTextSize={16}
                          content={practiceMarkdown(entry.explanation, workspaceId)}
                        />
                      </div>
                    )}
                    {entry.ai_judgment && !aiJudgment && (
                      <div className="mt-3 border-t border-border pt-3">
                        <h3 className="mb-1 font-medium">{t('Mistake diagnosis')}</h3>
                        <Markdown
                          learningTextSize={16}
                          content={entry.ai_judgment}
                          allowHtml={false}
                        />
                      </div>
                    )}
                  </div>
                </div>
                {sources.map(source => (
                  <a
                    key={`${source.document_id}:${source.page}:${source.number}`}
                    href={questionImportSourceUrl(source, workspaceId)}
                    target="_blank"
                    rel="noreferrer"
                    className="mr-3 mt-3 inline-flex items-center gap-1 text-xs text-primary hover:underline"
                  >
                    {t(
                      source.source_kind === 'photo' ? 'Open original photo' : 'Open original PDF'
                    )}{' '}
                    · {source.filename} · {source.page}
                    <ExternalLink size={12} aria-hidden="true" />
                  </a>
                ))}
              </div>

              {verdict === 'incorrect' ? (
                <div className="flex flex-wrap items-center justify-between gap-4">
                  <p className="text-xs text-muted-foreground">{t('Practice again this round')}</p>
                  <button
                    type="button"
                    disabled={busy || judging || conflict}
                    onClick={() => void rate('again')}
                    className="rounded-xl bg-primary px-5 py-2.5 text-sm font-medium text-primary-foreground disabled:opacity-40"
                  >
                    {t('Practice again')}
                  </button>
                </div>
              ) : verdict === 'partial' || (verdict === 'correct' && hintsUsed > 0) ? (
                <div>
                  <h3 className="text-sm font-medium">
                    {verdict === 'partial'
                      ? t('Partially correct — choose Again or Hard')
                      : t('Solved with hints — choose Again or Hard')}
                  </h3>
                  <p className="mt-1 text-xs text-muted-foreground">
                    {t(
                      'Good and Easy are locked when an answer is partial or hints were used so you can reinforce it cleanly next time.'
                    )}
                  </p>
                  <div className="mt-3 grid grid-cols-2 gap-2">
                    {RATINGS.filter(r => r.value === 'again' || r.value === 'hard').map(rating => (
                      <button
                        key={rating.value}
                        type="button"
                        disabled={busy || judging || conflict}
                        onClick={() => void rate(rating.value)}
                        className="rounded-xl border border-border p-3 text-left transition hover:border-primary hover:bg-primary/5 disabled:cursor-not-allowed disabled:opacity-35"
                      >
                        <span className="block text-sm font-semibold">{t(rating.label)}</span>
                        <span className="mt-1 block text-xs text-muted-foreground">
                          {t(rating.description)}
                        </span>
                      </button>
                    ))}
                  </div>
                </div>
              ) : verdict === 'correct' ? (
                <div className="flex flex-wrap items-center justify-between gap-4">
                  <p className="text-xs text-muted-foreground">
                    {t(
                      'Mastered questions leave this round and return when your next review is due.'
                    )}
                  </p>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={busy || judging || conflict}
                      onClick={() => void rate('easy')}
                      className="rounded-xl border border-border px-4 py-2.5 text-sm hover:bg-muted disabled:opacity-40"
                    >
                      {t('Easy')}
                    </button>
                    <button
                      type="button"
                      disabled={busy || judging || conflict}
                      onClick={() => void rate('good')}
                      className="rounded-xl bg-primary px-5 py-2.5 text-sm font-medium text-primary-foreground disabled:opacity-40"
                    >
                      {t('Mastered · Next question')}
                    </button>
                  </div>
                </div>
              ) : (
                <div>
                  <h3 className="text-sm font-medium">{t('How well did you remember?')}</h3>
                  <p className="mt-1 text-xs text-muted-foreground">
                    {cappedAtHard
                      ? t('Using hints caps this round’s rating at Hard.')
                      : t(
                          'Mastered questions leave this round and return when your next review is due.'
                        )}
                  </p>
                  <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
                    {RATINGS.map(rating => {
                      const lockedByCap =
                        cappedAtHard && (rating.value === 'good' || rating.value === 'easy')
                      return (
                        <button
                          key={rating.value}
                          aria-label={`${t(rating.label)} ${t(rating.description)}`}
                          type="button"
                          disabled={
                            busy ||
                            judging ||
                            conflict ||
                            lockedByCap ||
                            (!!submission.current && submission.current.rating !== rating.value)
                          }
                          onClick={() => void rate(rating.value, true)}
                          className="rounded-xl border border-border p-3 text-left transition hover:border-primary hover:bg-primary/5 disabled:cursor-not-allowed disabled:opacity-35"
                        >
                          <span className="block text-sm font-semibold">{t(rating.label)}</span>
                          <span className="mt-1 block text-xs text-muted-foreground">
                            {t(rating.description)}
                          </span>
                        </button>
                      )
                    })}
                  </div>
                </div>
              )}
              {busy && (
                <p role="status" className="flex items-center gap-2 text-sm">
                  <Loader2 size={15} className="animate-spin" />
                  {t('Saving review…')}
                </p>
              )}
            </div>
          )}
        </>
      )}
    </div>
  )
}
