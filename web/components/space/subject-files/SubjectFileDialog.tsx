'use client'

import { useId, useMemo, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import Modal from '@/components/common/Modal'
import { pageActionClass } from '@/components/layout/FeaturePage'
import type { SchemaLibraryFile as LibraryFile } from '@/contracts/generated/api'
import { formatBytes } from '@/lib/doc-attachments'
import { updateSubjectFile, uploadSubjectFile } from '@/lib/file-library-api'
import type { TextbookCatalog } from '@/lib/notebook-api'
import { notify } from '@/lib/notifications'
import {
  textbookReferenceLabel,
  textbookSectionsForSubject,
} from '@/lib/textbook-catalog'

const FIELD_CLASS =
  'w-full min-w-0 rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]'

type PendingFile = { file: File; error?: string }

export function SubjectFileDialog({
  file,
  subjects,
  textbookCatalog,
  initialSubject,
  maxUploadBytes,
  workspaceId,
  onClose,
  onSaved,
}: {
  file?: LibraryFile
  subjects: { id: string; label: string }[]
  textbookCatalog: TextbookCatalog | null
  initialSubject: string
  maxUploadBytes: number
  workspaceId: string
  onClose: () => void
  onSaved: (uploadedSubject: string | undefined, done: boolean) => void
}) {
  const { t } = useTranslation()
  const formId = useId()
  const textbookSelectId = useId()
  const [subject, setSubject] = useState(file?.subject ?? initialSubject)
  const [textbookSectionId, setTextbookSectionId] = useState(
    file?.textbook_section_id ?? ''
  )
  const [filename, setFilename] = useState(file?.filename ?? '')
  const [files, setFiles] = useState<PendingFile[]>([])
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState(0)
  const [error, setError] = useState('')
  const name = filename.trim()
  const originalSection = file?.textbook_section_id ?? ''
  const subjectSections = useMemo(
    () => textbookSectionsForSubject(textbookCatalog, subject),
    [textbookCatalog, subject]
  )
  const textbookGroups = useMemo(() => {
    const groups = new Map<
      string,
      { key: string; label: string; options: { id: string; label: string }[] }
    >()
    for (const item of subjectSections) {
      const edition = item.subject.edition.trim()
      const key = `${edition}:${item.volume.id}`
      let group = groups.get(key)
      if (!group) {
        group = {
          key,
          label: edition ? `${edition} · ${item.volume.title}` : item.volume.title,
          options: [],
        }
        groups.set(key, group)
      }
      group.options.push({
        id: item.section.id,
        label: `${item.chapter.number} ${item.chapter.title} · ${item.section.number} ${item.section.title}`,
      })
    }
    return [...groups.values()]
  }, [subjectSections])
  const selectedSectionMissing = Boolean(
    textbookSectionId &&
      !subjectSections.some(item => item.section.id === textbookSectionId)
  )
  const hasChanges = file
    ? name.length > 0 &&
      (name !== file.filename ||
        subject !== file.subject ||
        textbookSectionId !== originalSection)
    : files.length > 0

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!hasChanges || busy) return
    setBusy(true)
    setError('')
    try {
      if (file) {
        await updateSubjectFile(
          file.id,
          {
            filename: name === file.filename ? undefined : name,
            subject: subject === file.subject ? undefined : subject,
            textbook_section_id:
              textbookSectionId === originalSection ? undefined : textbookSectionId,
          },
          workspaceId
        )
        notify(t('File updated.'), { tone: 'success' })
        onSaved(undefined, true)
      } else {
        const failed: PendingFile[] = []
        for (const [index, item] of files.entries()) {
          setProgress(index + 1)
          if (item.file.size > maxUploadBytes) {
            failed.push({
              file: item.file,
              error: t('File exceeds the {{size}} limit.', { size: formatBytes(maxUploadBytes) }),
            })
            continue
          }
          try {
            await uploadSubjectFile(item.file, subject, workspaceId, textbookSectionId)
          } catch (failure) {
            failed.push({
              file: item.file,
              error:
                failure instanceof Error ? t(failure.message) : t('Could not upload the file.'),
            })
          }
        }
        setFiles(failed)
        if (failed.length < files.length) onSaved(subject, failed.length === 0)
      }
    } catch (failure) {
      setError(failure instanceof Error ? t(failure.message) : t('Could not save the file.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      isOpen
      width="sm"
      title={t(file ? 'Edit file' : 'Upload files')}
      onClose={onClose}
      closeOnBackdrop={!busy}
      closeOnEscape={!busy}
      showCloseButton={!busy}
      footer={
        <div className="flex flex-wrap items-center justify-end gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={onClose}
            className={pageActionClass('secondary')}
          >
            {t('Cancel')}
          </button>
          <button
            type="submit"
            form={formId}
            disabled={busy || !hasChanges}
            className={pageActionClass()}
          >
            {file ? t(busy ? 'Saving' : 'Save changes') : t(busy ? 'Uploading…' : 'Upload')}
          </button>
        </div>
      }
    >
      <form id={formId} onSubmit={submit} className="space-y-4 p-4">
        <label className="block space-y-1.5 text-sm font-medium">
          <span>{t('Subject')}</span>
          <select
            data-autofocus
            className={FIELD_CLASS}
            value={subject}
            disabled={busy}
            onChange={event => {
              setSubject(event.target.value)
              setTextbookSectionId('')
            }}
          >
            {subjects.map(option => (
              <option key={option.id} value={option.id}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <div className="space-y-1.5 text-sm font-medium">
          <label htmlFor={textbookSelectId} className="block">
            {t('Textbook index')}
          </label>
          <select
            id={textbookSelectId}
            className={FIELD_CLASS}
            value={textbookSectionId}
            disabled={busy}
            onChange={event => setTextbookSectionId(event.target.value)}
          >
            <option value="">{t('Not bound to a textbook index')}</option>
            {selectedSectionMissing && (
              <option value={textbookSectionId}>
                {textbookReferenceLabel(textbookCatalog, textbookSectionId) ||
                  textbookSectionId}
              </option>
            )}
            {textbookGroups.map(group => (
              <optgroup key={group.key} label={group.label}>
                {group.options.map(option => (
                  <option key={option.id} value={option.id}>
                    {option.label}
                  </option>
                ))}
              </optgroup>
            ))}
          </select>
          <p className="text-xs font-normal text-[var(--muted-foreground)]">
            {subjectSections.length === 0
              ? t('No textbook index is available for this subject yet.')
              : t('Bind files to a textbook section under this subject.')}
          </p>
        </div>
        {file ? (
          <label className="block space-y-1.5 text-sm font-medium">
            <span>{t('File name')}</span>
            <input
              className={FIELD_CLASS}
              value={filename}
              maxLength={255}
              disabled={busy}
              required
              onChange={event => setFilename(event.target.value)}
            />
          </label>
        ) : (
          <div className="space-y-2">
            <label
              className={`${pageActionClass('secondary')} cursor-pointer focus-within:ring-2 focus-within:ring-[var(--ring)]`}
            >
              <span>{t('Choose files')}</span>
              <input
                type="file"
                multiple
                disabled={busy}
                onChange={event => {
                  setFiles(Array.from(event.target.files ?? [], file => ({ file })))
                  event.target.value = ''
                }}
                className="sr-only"
              />
            </label>
            <p className="text-xs text-[var(--muted-foreground)]">
              {t('Up to {{size}} per file', { size: formatBytes(maxUploadBytes) })}
            </p>
            {files.length > 0 && (
              <ul
                aria-label={t('Selected files')}
                className="max-h-40 divide-y divide-[var(--border)] overflow-auto rounded-lg border border-[var(--border)]"
              >
                {files.map((item, index) => (
                  <li key={`${item.file.name}-${index}`} className="px-3 py-2 text-sm">
                    <div className="flex justify-between gap-3">
                      <span className="min-w-0 [overflow-wrap:anywhere]">{item.file.name}</span>
                      <span className="shrink-0 text-xs text-[var(--muted-foreground)]">
                        {formatBytes(item.file.size)}
                      </span>
                    </div>
                    {item.error && (
                      <p role="alert" className="mt-1 text-xs text-red-600 dark:text-red-400">
                        {item.error}
                      </p>
                    )}
                  </li>
                ))}
              </ul>
            )}
            {busy && (
              <p role="status" className="text-sm">
                {t('Uploading {{current}} of {{total}}…', {
                  current: progress,
                  total: files.length,
                })}
              </p>
            )}
          </div>
        )}
        {error && (
          <p role="alert" className="text-sm text-red-600 dark:text-red-400">
            {error}
          </p>
        )}
      </form>
    </Modal>
  )
}
