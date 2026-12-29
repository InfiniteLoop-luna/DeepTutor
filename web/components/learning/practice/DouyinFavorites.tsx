'use client'

import { useTranslation } from 'react-i18next'
import { useCallback, useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { BookOpen, ExternalLink, FileUp, RefreshCw, Search, Video } from 'lucide-react'
import {
  getDouyinHistory,
  syncDouyin,
  type DouyinHistory,
  type DouyinReport,
  type DouyinSource,
  type DouyinWork,
} from '@/lib/practice-api'
import { candidates, FAVORITES, pastedWorks, workUrl } from '@/lib/douyin-favorites'
import { questionBankRoute } from '@/lib/learning-routes'
import { browserStorage } from '@/shared/storage'
import Tooltip from '@/shared/ui/Tooltip'
import { button, DouyinEditor, field, primary } from './DouyinEditor'

function Report({ report }: { report: DouyinReport }) {
  const { t } = useTranslation()
  return (
    <div className="space-y-3" role="status">
      <h3 className="text-base font-semibold">
        {report.applied
          ? t('Update complete')
          : report.preview.length
            ? t('Update preview')
            : t('No new items to add')}
      </h3>
      <p>
        {t(
          'New {{added}} · Linked {{linked}} · Notes {{notes}} · Duplicates {{skipped}} · Excluded posts {{excluded}}',
          {
            added: report.created,
            linked: report.linked,
            notes: report.notes,
            skipped: report.skipped,
            excluded: report.excluded,
          }
        )}
      </p>
      {report.issues.length > 0 && (
        <div className="space-y-1 rounded-lg bg-amber-500/10 p-3">
          <strong>
            {t('Skipping {{total}} items that need review', { total: report.issues.length })}
          </strong>
          {report.issues.map((issue, i) => (
            <p key={i}>
              {issue.title} · {issue.reason}
            </p>
          ))}
        </div>
      )}
      {!report.applied && (
        <div className="max-h-96 divide-y divide-border overflow-auto">
          {report.preview.map((row, i) => (
            <details key={i} className="py-3">
              <summary className="cursor-pointer">
                <span className="mr-2 font-medium text-primary">
                  {
                    { linked: t('Link existing'), created: t('New question'), note: t('Note') }[
                      row.action
                    ]
                  }
                </span>
                {row.text}
              </summary>
              <p className="mt-2 text-xs text-muted-foreground">
                {row.title} · {row.knowledge_points?.join('、')}
              </p>
              {Object.entries(row.options ?? {}).map(([key, value]) => (
                <p key={key}>
                  {key}. {value}
                </p>
              ))}
              {row.answer && (
                <p className="my-2 font-medium">
                  {t('Answer')} {row.answer}
                </p>
              )}
              <p className="whitespace-pre-wrap">{row.explanation}</p>
            </details>
          ))}
        </div>
      )}
    </div>
  )
}

function History({
  history,
  workspaceId,
  edit,
  disabled,
}: {
  history: DouyinHistory
  workspaceId: string
  edit: (s: DouyinSource) => void
  disabled: boolean
}) {
  const { t } = useTranslation()
  const [q, setQ] = useState('')
  const [limit, setLimit] = useState(12)
  const keyword = q.trim().toLowerCase()
  const matches = history.works.filter(w =>
    [
      w.title,
      w.author,
      w.video_id,
      ...w.notes.flatMap(n => [n.summary, ...n.knowledge_points]),
      ...w.questions.flatMap(n => [n.question, ...n.knowledge_points]),
    ].some(text => text.toLowerCase().includes(keyword))
  )
  if (!history.works.length)
    return (
      <p className="rounded-xl border border-dashed border-border p-6 text-center text-muted-foreground">
        {t('Review a high school math favorite to find it here by concept.')}
      </p>
    )
  return (
    <section className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="text-base font-semibold">
          {t('Reviewed posts')}{' '}
          <span className="font-normal text-muted-foreground">{matches.length}</span>
        </h3>
        <label className="relative w-full sm:w-72">
          <Search size={15} className="absolute left-3 top-4 text-muted-foreground" />
          <input
            className={field + ' pl-9'}
            type="search"
            placeholder={t('Search questions, concepts, notes or authors')}
            aria-label={t('Search reviewed posts')}
            value={q}
            onChange={e => {
              setQ(e.target.value)
              setLimit(12)
            }}
          />
        </label>
      </div>
      <div className="divide-y divide-border rounded-xl border border-border bg-card">
        {matches.slice(0, limit).map(w => (
          <details key={w.video_id} className="group px-4 py-3">
            <summary className="cursor-pointer font-medium">
              {w.title}
              <span className="mt-1.5 block pl-4 text-xs font-normal text-muted-foreground">
                {[
                  w.author,
                  w.kind === 'video' ? t('Video') : t('Photo post'),
                  t('{{total}} questions', { total: w.questions.length }),
                  t('{{total}} notes', { total: w.notes.length }),
                  [...new Set([...w.questions, ...w.notes].flatMap(n => n.knowledge_points))]
                    .slice(0, 5)
                    .join(' · '),
                ]
                  .filter(Boolean)
                  .join('  ·  ')}
              </span>
            </summary>
            <div className="mt-4 space-y-3 pl-4">
              {w.questions.map(item => (
                <Link
                  key={item.id}
                  className="block hover:text-primary"
                  href={questionBankRoute(
                    new URLSearchParams({ view: 'bank', question: String(item.id) }),
                    workspaceId
                  )}
                >
                  <span className="mb-1 block text-xs text-muted-foreground">
                    {item.location} · {item.knowledge_points.join('、')}
                  </span>
                  {item.question} <span className="text-primary">{t('Practice →')}</span>
                </Link>
              ))}
              {w.notes.map((item, i) => (
                <div key={i} className="rounded-lg bg-muted/60 p-3">
                  <p className="mb-1 text-xs text-muted-foreground">
                    {item.location} · {item.knowledge_points.join('、')}
                  </p>
                  <p className="whitespace-pre-wrap">{item.summary}</p>
                </div>
              ))}
              <div className="flex gap-2">
                <a className={button} href={workUrl(w)} target="_blank" rel="noopener noreferrer">
                  {t('Source post')} <ExternalLink size={14} />
                </a>
                <button className={button} disabled={disabled} onClick={() => edit(w)}>
                  {t('Add questions or notes')}
                </button>
              </div>
            </div>
          </details>
        ))}
      </div>
      {matches.length > limit && (
        <button className={button} onClick={() => setLimit(limit + 12)}>
          {t('Load more')}
        </button>
      )}
    </section>
  )
}

export function DouyinFavorites({
  workspaceId,
  onImported,
}: {
  workspaceId: string
  onImported: () => void
}) {
  const { t } = useTranslation()
  const [history, setHistory] = useState<DouyinHistory>()
  const [queue, setQueue] = useState<DouyinSource[]>([])
  const [editing, setEditing] = useState<DouyinSource>()
  const [preview, setPreview] = useState<{ works: DouyinWork[]; report: DouyinReport }>()
  const [done, setDone] = useState<DouyinReport>()
  const [checked, setChecked] = useState(false)
  const [paste, setPaste] = useState('')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [helper, setHelper] = useState(false)
  const [scanId, setScanId] = useState('')
  const top = useRef<HTMLDivElement>(null)
  const pasteBox = useRef<HTMLDetailsElement>(null)
  const storageKey = 'dt.douyin.pending.v1.' + workspaceId
  const refresh = useCallback(async () => {
    const result = await getDouyinHistory(workspaceId)
    setHistory(result)
    const known = new Set(result.works.map(w => w.video_id))
    setQueue(prev => prev.filter(w => !known.has(w.video_id)))
  }, [workspaceId])

  useEffect(() => {
    let active = true
    async function initialize() {
      try {
        const data = await getDouyinHistory(workspaceId)
        if (!active) return
        setHistory(data)
        setHelper(document.documentElement.dataset.dtDouyin === '1')
        try {
          const saved = JSON.parse(browserStorage.readRaw('local', storageKey) || '[]')
          if (Array.isArray(saved)) {
            const known = new Set(data.works.map(w => w.video_id))
            setQueue(saved.flatMap(s => candidates([s], known, true).works))
          }
        } catch {
          /* The queue also works for this visit when local storage is disabled. */
        }
      } catch (e) {
        if (active) setError(String(e))
      }
    }
    void initialize()
    return () => {
      active = false
    }
  }, [storageKey, workspaceId])
  useEffect(() => {
    if (history) {
      browserStorage.writeRaw('local', storageKey, JSON.stringify(queue))
    }
  }, [queue, history, storageKey])

  const ingest = useCallback(
    (rows: unknown[], manual: boolean) => {
      const known = new Set([...(history?.works ?? []), ...queue].map(w => w.video_id))
      const batch = candidates(rows, known, manual)
      setError('')
      setDone(undefined)
      if (!rows.length) {
        setNote(t('No posts found. Sign in and open all favorites, or paste the full post URL.'))
        return
      }
      setNote(
        t(
          'To review {{added}} · Known {{known}} · Filtered by title {{filtered}}. Only loaded posts were checked.',
          { added: batch.works.length, known: batch.skipped, filtered: batch.filtered }
        )
      )
      setQueue(prev => [...batch.works, ...prev])
      setPaste('')
      if (pasteBox.current) pasteBox.current.open = false
    },
    [history, queue, t]
  )

  useEffect(() => {
    if (!scanId) return
    function receive(event: MessageEvent) {
      if (
        event.origin !== location.origin ||
        event.source !== window ||
        event.data?.type !== 'dt.douyin.result' ||
        event.data.id !== scanId
      )
        return
      setScanId('')
      if (typeof event.data.error === 'string' && event.data.error) setError(event.data.error)
      else if (Array.isArray(event.data.works)) ingest(event.data.works, false)
    }
    window.addEventListener('message', receive)
    const timer = window.setTimeout(() => {
      setScanId('')
      setError(t('Timed out. Check your Douyin login or paste the post URL.'))
    }, 180000)
    return () => {
      window.removeEventListener('message', receive)
      window.clearTimeout(timer)
    }
  }, [scanId, ingest, t])

  function moveTop() {
    top.current?.scrollIntoView?.({ block: 'start', behavior: 'smooth' })
  }
  function edit(source: DouyinSource) {
    setDone(undefined)
    setError('')
    setNote('')
    setEditing(source)
    moveTop()
  }
  async function check(works: DouyinWork[], commit = false) {
    setBusy(commit ? t('Saving to the question bank…') : t('Comparing with the question bank…'))
    setError('')
    setDone(undefined)
    try {
      const report = await syncDouyin(works, commit, workspaceId)
      setChecked(false)
      if (commit) {
        setDone(report)
        setEditing(undefined)
        setPreview(undefined)
        setNote('')
        onImported()
        await refresh()
      } else setPreview({ works, report })
    } catch (e) {
      setError(
        e instanceof Error && e.message.includes('422')
          ? t('Check post IDs, education level and clip fields.')
          : String(e)
      )
    } finally {
      setBusy('')
      moveTop()
    }
  }
  async function importFiles(files: File[]) {
    if (!files.length) return
    setError('')
    try {
      if (files.reduce((n, f) => n + f.size, 0) > 5 * 1024 * 1024)
        throw new Error(t('Files must total 5 MB or less'))
      const works = []
      for (const file of files) {
        const data = JSON.parse((await file.text()).replace(/^\uFEFF/, ''))
        const rows = Array.isArray(data) ? data : data?.works
        if (!Array.isArray(rows) || !rows.length)
          throw new Error(t('Choose a reviewed JSON list of posts.'))
        works.push(...rows)
      }
      await check(works)
    } catch (e) {
      setError(e instanceof SyntaxError ? t('Cannot read JSON. Check the file format.') : String(e))
    }
  }
  if (!history)
    return (
      <p role={error ? 'alert' : 'status'}>{error || t('Loading favorites for this workspace…')}</p>
    )
  const count = new Set(history.works.flatMap(w => w.questions.map(q => q.id))).size
  const locked = !!(busy || scanId || preview || editing)
  return (
    <div ref={top} className="scroll-mt-4 space-y-5 break-words text-sm text-foreground">
      <section className="space-y-4 rounded-2xl border border-border bg-card p-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h2 className="flex items-center gap-2 text-lg font-semibold">
              <Video size={20} className="text-primary" />
              {t('Douyin favorites · High school math')}
            </h2>
            <p className="mt-2 text-muted-foreground">
              {t('{{works}} posts · {{questions}} questions · {{notes}} notes', {
                works: history.works.length,
                questions: count,
                notes: history.works.reduce((n, w) => n + w.notes.length, 0),
              })}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            {history.sets.map(s => (
              <Tooltip key={s.id} label={s.name}>
                <Link
                  aria-label={`${t('Open practice set')} ${s.name}（${s.size}）`}
                  className={button}
                  href={questionBankRoute(
                    new URLSearchParams({ view: 'sets', set: s.id }),
                    workspaceId
                  )}
                >
                  <BookOpen size={15} />
                  {t('Open practice set')}
                  {history.sets.length > 1 ? ' ' + s.name : ''}（{s.size}）
                </Link>
              </Tooltip>
            ))}
            <button
              className={primary}
              disabled={locked}
              data-douyin-scan={helper ? 'true' : undefined}
              onClick={() => {
                setError('')
                setDone(undefined)
                if (!helper) {
                  if (pasteBox.current) pasteBox.current.open = true
                  return
                }
                const id = crypto.randomUUID()
                setScanId(id)
                window.postMessage({ type: 'dt.douyin.scan', id }, location.origin)
              }}
            >
              <RefreshCw size={15} className={scanId ? 'animate-spin' : ''} />
              {scanId ? t('Waiting for Douyin…') : t('Check for new favorites')}
            </button>
          </div>
        </div>
        {!locked && (
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-sm">
            <a
              className="inline-flex items-center gap-1 font-medium text-primary"
              href={FAVORITES}
              target="_blank"
              rel="noopener noreferrer"
            >
              {t('Open Douyin favorites')} <ExternalLink size={13} />
            </a>
            <button
              className="font-medium hover:text-primary"
              onClick={() => {
                if (pasteBox.current) pasteBox.current.open = true
              }}
            >
              {t('Paste post links')}
            </button>
            <label className="inline-flex cursor-pointer items-center gap-1 font-medium hover:text-primary focus-within:ring-2">
              <FileUp size={15} />
              {t('Import reviewed JSON')}
              <input
                className="sr-only"
                type="file"
                multiple
                accept=".json"
                onChange={e => {
                  const files = Array.from(e.target.files ?? [])
                  e.target.value = ''
                  void importFiles(files)
                }}
              />
            </label>
          </div>
        )}
        {scanId && (
          <p>
            {t(
              'Sign in on the new Douyin page, select all favorites and send them to the question bank.'
            )}{' '}
            <button className="text-primary" onClick={() => setScanId('')}>
              {t('Stop waiting')}
            </button>
          </p>
        )}
        {!locked && (
          <details ref={pasteBox} className="rounded-xl bg-muted/50 px-4 py-3">
            <summary className="cursor-pointer text-muted-foreground">
              {helper
                ? t('Or paste favorites here')
                : t('Paste favorites or enable the browser helper')}
            </summary>
            <div className="mt-3 space-y-3">
              <p>
                {t(
                  'Copy recent cards from Favorites, or paste titles and full URLs one per line. Batches are filtered by math keywords. Paste a missed link separately.'
                )}
              </p>
              <textarea
                aria-label={t('Douyin favorites links')}
                rows={3}
                className={field}
                placeholder={t('Example: High school math https://www.douyin.com/video/…')}
                value={paste}
                onChange={e => setPaste(e.target.value)}
                onPaste={e => {
                  const html = e.clipboardData.getData('text/html')
                  if (html) {
                    const rows = pastedWorks(e.clipboardData.getData('text/plain'), html)
                    if (rows.length) {
                      e.preventDefault()
                      ingest(rows, true)
                    }
                  }
                }}
              />
              <button
                className={button}
                disabled={!paste.trim()}
                onClick={() => ingest(pastedWorks(paste), true)}
              >
                {t('Check links for duplicates')}
              </button>
              {!helper && (
                <p className="text-xs leading-5 text-muted-foreground">
                  {t(
                    'The optional helper sends only confirmed cards. Open Chrome Extensions, enable Developer mode, choose Load unpacked, select web/public/douyin-helper in DeepTutor, then refresh this page. Local port 3782 only.'
                  )}
                </p>
              )}
            </div>
          </details>
        )}
        <p className="text-xs text-muted-foreground">
          {t(
            'Only new items are added. Removing favorites keeps questions and attempts. Middle school, entrance exams and mixed levels are excluded.'
          )}
        </p>
      </section>
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {busy && <p role="status">{busy}</p>}
      {note && <p role="status">{note}</p>}
      {done && (
        <section className="rounded-xl bg-emerald-500/10 p-4">
          <Report report={done} />
        </section>
      )}
      {preview && (
        <section className="space-y-4 rounded-2xl border border-border bg-card p-5">
          <Report report={preview.report} />
          {preview.report.preview.length > 0 && (
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={checked}
                onChange={e => setChecked(e.target.checked)}
              />
              {t('I checked the questions, answers and sources. All items are high school math.')}
            </label>
          )}
          <div className="flex gap-2">
            <button
              disabled={!!busy}
              className={button}
              onClick={() => {
                setPreview(undefined)
                setError('')
              }}
            >
              {editing ? t('Back to editing') : t('Close preview')}
            </button>
            {preview.report.preview.length > 0 && (
              <button
                disabled={!!busy || !checked}
                className={primary}
                onClick={() => void check(preview.works, true)}
              >
                {t('Confirm additions')}
              </button>
            )}
          </div>
        </section>
      )}
      {editing && (
        <div hidden={!!preview}>
          <DouyinEditor
            source={editing}
            workspaceId={workspaceId}
            sections={history.sections}
            preview={works => void check(works)}
            close={() => {
              setEditing(undefined)
              setError('')
            }}
            busy={!!busy}
          />
        </div>
      )}
      {queue.length > 0 && !locked && (
        <section className="space-y-3">
          <h3 className="text-base font-semibold">
            {t('To review ·')} {queue.length}
          </h3>
          <div className="max-h-80 divide-y divide-border overflow-y-auto rounded-xl border border-border">
            {queue.map(w => (
              <div key={w.video_id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                <a
                  target="_blank"
                  rel="noopener noreferrer"
                  href={workUrl(w)}
                  className="min-w-40 flex-1 hover:text-primary"
                >
                  {w.title || workUrl(w)} <ExternalLink size={13} className="inline" />
                </a>
                <button className={button} onClick={() => edit(w)}>
                  {t('Review post details')}
                </button>
                <button
                  className="text-muted-foreground"
                  onClick={() => setQueue(prev => prev.filter(s => s.video_id !== w.video_id))}
                >
                  {t('Remove from list')}
                </button>
              </div>
            ))}
          </div>
        </section>
      )}
      <History history={history} workspaceId={workspaceId} edit={edit} disabled={locked} />
    </div>
  )
}
