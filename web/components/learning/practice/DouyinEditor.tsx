'use client'

import { useTranslation } from 'react-i18next'
import { useState } from 'react'
import { ExternalLink, ImagePlus, Plus, Sparkles } from 'lucide-react'
import {
  extractDouyin,
  readDouyinFrames,
  type DouyinClip,
  type DouyinSource,
  type DouyinWork,
} from '@/lib/practice-api'
import { excluded, workUrl } from '@/lib/douyin-favorites'

export const field =
  'mt-1 w-full rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground outline-none focus:border-primary'
export const button =
  'inline-flex items-center justify-center gap-1.5 rounded-lg border border-border bg-card px-3 py-2 text-sm font-medium hover:bg-muted disabled:opacity-50'
export const primary =
  'inline-flex items-center justify-center gap-2 rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50'

function ClipEditor({
  clip,
  index,
  sections,
  change,
  remove,
}: {
  clip: DouyinClip
  index: number
  sections: Record<string, string>
  change: (patch: Partial<DouyinClip>) => void
  remove: () => void
}) {
  const { t } = useTranslation()
  const types = {
    short_answer: t('Written answer'),
    fill_blank: t('Fill in the blank'),
    single_choice: t('Single choice'),
    multi_choice: t('Multiple choice'),
    true_false: t('True or false'),
  }
  const [points, setPoints] = useState(clip.knowledge_points?.join('、') ?? '')
  const [derived, setDerived] = useState(!!clip.derived_answer)
  const answer = derived ? 'derived_answer' : 'video_answer'
  const solution = derived ? 'supplement' : 'video_solution'
  const choice = clip.question_type === 'single_choice' || clip.question_type === 'multi_choice'
  const note = clip.status === 'note'
  const options = clip.options ?? {}
  return (
    <div className="space-y-3 rounded-xl border border-border bg-background/50 p-4">
      <div className="flex items-center justify-between">
        <h4 className="font-semibold">
          {note ? t('Concept note') : t('Question')} {index + 1}
        </h4>
        <button
          type="button"
          className="text-sm text-muted-foreground hover:text-destructive"
          onClick={remove}
        >
          {t('Remove this item')}
        </button>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <label>
          {t('Location in source')}
          <input
            value={clip.location ?? ''}
            onChange={e => change({ location: e.target.value })}
            className={field}
            placeholder={t('For example, 00:35 or image 2')}
            maxLength={200}
          />
        </label>
        <label>
          {t('Knowledge points')}
          <input
            value={points}
            onChange={e => {
              setPoints(e.target.value)
              change({
                knowledge_points: e.target.value
                  .split(/[、,，;；]/)
                  .map(s => s.trim())
                  .filter(Boolean),
              })
            }}
            className={field}
            placeholder={t('Separate concepts with commas')}
          />
        </label>
      </div>
      {note ? (
        <label className="block">
          {t('Note text')}
          <textarea
            className={field}
            rows={4}
            value={clip.summary ?? ''}
            onChange={e => change({ summary: e.target.value })}
          />
        </label>
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-2">
            <label>
              {t('Question type')}
              <select
                className={field}
                value={clip.question_type ?? 'short_answer'}
                onChange={e =>
                  change({
                    question_type: e.target.value as DouyinClip['question_type'],
                    options: e.target.value.endsWith('choice') ? options : {},
                  })
                }
              >
                {Object.entries(types).map(([id, name]) => (
                  <option key={id} value={id}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              {t('Textbook section')}
              <select
                className={field}
                value={clip.textbook_section_id ?? ''}
                onChange={e => change({ textbook_section_id: e.target.value })}
              >
                <option value="">{t('Leave section unassigned')}</option>
                {Object.entries(sections).map(([id, name]) => (
                  <option key={id} value={id}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <label className="block">
            {t('Question text')}
            <textarea
              className={field}
              rows={3}
              value={clip.question ?? ''}
              onChange={e => change({ question: e.target.value })}
            />
          </label>
          {choice && (
            <div className="grid gap-2 sm:grid-cols-2">
              {Array.from(
                { length: Math.min(10, Math.max(4, Object.keys(options).length + 1)) },
                (_, i) => String.fromCharCode(65 + i)
              ).map(letter => (
                <label key={letter}>
                  {t('Option')} {letter}
                  <input
                    className={field}
                    value={options[letter] ?? ''}
                    onChange={e => {
                      const next = { ...options, [letter]: e.target.value }
                      if (!e.target.value) delete next[letter]
                      change({ options: next })
                    }}
                  />
                </label>
              ))}
            </div>
          )}
          <div className="grid gap-3 sm:grid-cols-2">
            <label>
              {t('Answer source')}
              <select
                className={field}
                value={derived ? 'derived' : 'video'}
                onChange={e => {
                  const next = e.target.value === 'derived'
                  setDerived(next)
                  change({
                    [answer]: '',
                    [next ? 'derived_answer' : 'video_answer']: clip[answer] ?? '',
                  })
                }}
              >
                <option value="video">{t('From the original post')}</option>
                <option value="derived">{t('Independently derived')}</option>
              </select>
            </label>
            <label>
              {t('Answer')}
              <input
                className={field}
                value={clip[answer] ?? ''}
                placeholder={choice ? t('Enter the choice letters') : ''}
                onChange={e => change({ [answer]: e.target.value })}
              />
            </label>
          </div>
          {(solution === 'video_solution' || !!clip.video_solution) && (
            <label className="block">
              {t('Original explanation')}
              <textarea
                className={field}
                value={clip.video_solution ?? ''}
                rows={3}
                onChange={e => change({ video_solution: e.target.value })}
              />
            </label>
          )}
          <label className="block">
            {derived
              ? t('Independent derivation')
              : t('Supplementary solution if the source has none')}
            <textarea
              className={field}
              value={clip.supplement ?? ''}
              rows={3}
              onChange={e => change({ supplement: e.target.value })}
            />
          </label>
          <label className="block">
            {t('Verification')}
            <input
              className={field}
              value={clip.check ?? ''}
              onChange={e => change({ check: e.target.value })}
              placeholder={t('Substitute, check the domain, or try another method')}
            />
          </label>
        </>
      )}
    </div>
  )
}

export function DouyinEditor({
  source,
  sections,
  workspaceId,
  preview,
  close,
  busy,
}: {
  source: DouyinSource
  sections: Record<string, string>
  workspaceId: string
  preview: (works: DouyinWork[]) => void
  close: () => void
  busy: boolean
}) {
  const { t } = useTranslation()
  const [title, setTitle] = useState(source.title)
  const [author, setAuthor] = useState(source.author)
  const [text, setText] = useState('')
  const [pending, setPending] = useState('')
  const [error, setError] = useState('')
  const [clips, setClips] = useState<{ key: number; clip: DouyinClip }[]>([])
  const blocked = excluded(title) || excluded(text)
  function add(items: DouyinClip[]) {
    setClips(prev => [
      ...prev,
      ...items.map((clip, i) => ({ key: (prev.at(-1)?.key ?? 0) + i + 1, clip })),
    ])
  }
  async function processInput(images?: File[]) {
    if (pending) return
    setPending(images ? t('Reading screenshots locally…') : t('Extracting questions…'))
    setError('')
    try {
      if (images) {
        if (
          images.length > 4 ||
          images.reduce((sum, file) => sum + file.size, 0) > 10 * 1024 * 1024
        )
          throw new Error(t('Select up to four images, 10 MB in total.'))
        const result = await readDouyinFrames(images, workspaceId)
        setText(prev => [prev, result.text].filter(Boolean).join('\n\n'))
      } else {
        const items = await extractDouyin(title, text, workspaceId)
        if (!items.length)
          throw new Error(
            t(
              'No complete high school math question or note found. Add more context or enter it manually.'
            )
          )
        add(items)
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setPending('')
    }
  }
  return (
    <fieldset
      disabled={!!pending || busy}
      className="min-w-0 space-y-4 rounded-2xl border border-border bg-card p-4 sm:p-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-base font-semibold">{t('Review post')}</h3>
        <a
          href={workUrl(source)}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-primary"
        >
          {t('Check original')} <ExternalLink size={14} />
        </a>
      </div>
      <div className="grid gap-3 sm:grid-cols-[2fr_1fr]">
        <label>
          {t('Post title')}
          <input
            className={field}
            maxLength={1000}
            value={title}
            onChange={e => setTitle(e.target.value)}
          />
        </label>
        <label>
          {t('Author (optional)')}
          <input
            className={field}
            maxLength={100}
            value={author}
            onChange={e => setAuthor(e.target.value)}
          />
        </label>
      </div>
      <label className="block">
        {t('Question, captions or explanation')}
        <textarea
          className={field}
          rows={5}
          value={text}
          onChange={e => setText(e.target.value)}
          onPaste={e => {
            const images = Array.from(e.clipboardData.files).filter(f =>
              f.type.startsWith('image/')
            )
            if (images.length) {
              e.preventDefault()
              void processInput(images)
            }
          }}
          placeholder={t(
            'Paste a screenshot here. Check formulas, indices and diagrams before extraction. A link alone cannot reveal the board in a video.'
          )}
        />
      </label>
      <div className="flex flex-wrap items-center gap-2">
        <label className={button + ' cursor-pointer focus-within:ring-2'}>
          <ImagePlus size={16} />
          {t('Read screenshots')}
          <input
            type="file"
            className="sr-only"
            multiple
            accept="image/png,image/jpeg,image/webp"
            onChange={e => {
              const files = Array.from(e.target.files ?? [])
              e.target.value = ''
              if (files.length) void processInput(files)
            }}
          />
        </label>
        <button
          className={button}
          disabled={!title.trim() || !text.trim() || text.length > 16000 || blocked}
          onClick={() => void processInput()}
        >
          <Sparkles size={15} />
          {t('Extract questions and concepts')}
        </button>
        <button className={button} onClick={() => add([{ status: 'ready' }])}>
          <Plus size={15} />
          {t('Enter a question')}
        </button>
        <button className={button} onClick={() => add([{ status: 'note' }])}>
          <Plus size={15} />
          {t('Concept note')}
        </button>
      </div>
      <p className="text-xs text-muted-foreground">
        {t(
          'Screenshots are read locally. Extraction sends this title and text to your configured DeepTutor model. Review the results.'
        )}
      </p>
      {pending && <p role="status">{pending}</p>}
      {(error || blocked || text.length > 16000) && (
        <p role="alert" className="text-destructive">
          {blocked
            ? t('Middle school and entrance exam material is excluded.')
            : text.length > 16000
              ? t('Split text longer than 16,000 characters into parts.')
              : error}
        </p>
      )}
      {clips.map(({ key, clip }, i) => (
        <ClipEditor
          key={key}
          clip={clip}
          index={i}
          sections={sections}
          change={patch =>
            setClips(prev =>
              prev.map(c => (c.key === key ? { key, clip: { ...c.clip, ...patch } } : c))
            )
          }
          remove={() => setClips(prev => prev.filter(c => c.key !== key))}
        />
      ))}
      <div className="flex justify-end gap-2">
        <button className={button} onClick={close}>
          {t('Cancel editing')}
        </button>
        <button
          className={primary}
          disabled={!clips.length || !title.trim() || blocked}
          onClick={() =>
            preview([
              {
                video_id: source.video_id,
                kind: source.kind,
                author,
                title,
                stage: '高中数学',
                items: clips.map(c => c.clip),
              },
            ])
          }
        >
          {t('Preview changes')}
        </button>
      </div>
    </fieldset>
  )
}
