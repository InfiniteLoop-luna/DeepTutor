'use client'

import { useId, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import type { QuestionPartPrompt } from '@/lib/notebook-api'
import type { PartResult } from '@/lib/practice-api'
import { answerValues } from '@/lib/practice-content'

export default function QuestionParts({
  parts, answer, onChange, disabled, results, renderContent,
}: {
  parts: QuestionPartPrompt[]
  answer: string
  onChange?: (value: string) => void
  disabled: boolean
  results?: PartResult[]
  renderContent: (text: string) => ReactNode
}) {
  const { t, i18n } = useTranslation()
  const group = useId()
  const values = answerValues(answer, parts.length)
  const format = (value: number) => value.toLocaleString(i18n.language, { maximumSignificantDigits: 4 })
  function update(index: number, value: string) {
    const next = values.map((v, i) => i === index ? value : v)
    onChange?.(next.some(v => v.trim()) ? JSON.stringify(next) : '')
  }
  return (
    <div className="mt-4 space-y-4">
      {parts.map((part, index) => {
        const label = t('Part {{number}}', { number: index + 1 })
        const result = results?.[index]
        const options = Object.entries(part.options)
        const multi = part.question_type === 'multi_choice'
        const selected = values[index].split(',')
        return (
          <fieldset key={index} className="min-w-0 space-y-2 rounded-xl border border-border p-3 text-sm"
            disabled={disabled || !onChange}>
            <legend className="px-1 font-medium">
              {label} · {t('paper.points', { points: format(part.points) })}
            </legend>
            {renderContent(part.question)}
            {multi && <p className="text-xs text-muted-foreground">{t('Select all correct answers')}</p>}
            {options.length ? options.map(([key, text]) => (
              <label key={key} className="flex items-baseline gap-2 rounded-lg border border-border p-2">
                <input type={multi ? 'checkbox' : 'radio'} name={group + '-' + index}
                  checked={selected.includes(key)}
                  onChange={() => update(index, multi
                    ? options.map(([k]) => k).filter(k => k === key ? !selected.includes(k) : selected.includes(k)).join(',')
                    : key)}
                />
                <span className="font-medium">{key}</span>
                <div className="min-w-0">{renderContent(text)}</div>
              </label>
            )) : (
              <textarea aria-label={label + ' · ' + t('Your answer')}
                value={values[index]} onChange={event => update(index, event.target.value)}
                maxLength={Math.max(values[index].length, 19000 - answer.length + values[index].length)}
                rows={part.question_type === 'short_answer' ? 4 : 2}
                className="w-full rounded-lg border border-border bg-background p-2" />
            )}
            {result && (
              <p className="text-sm font-medium text-primary">
                {result.earned_points == null ? t('paper.manual') :
                  format(result.earned_points) + ' / ' + format(result.points)}
                {part.knowledge_points.length > 0 && ' · ' + part.knowledge_points.join(' · ')}
              </p>
            )}
          </fieldset>
        )
      })}
    </div>
  )
}
