'use client'

import { useDeferredValue, useEffect, useMemo, useState } from 'react'
import { BookOpen, Download, FolderOpen, Pencil, Search, Trash2, Upload } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { PageHeader, pageActionClass } from '@/components/layout/FeaturePage'
import { ConfirmDialog } from '@/components/ui/ConfirmDialog'
import type {
  SchemaLibraryCatalog as LibraryCatalog,
  SchemaLibraryFile as LibraryFile,
} from '@/contracts/generated/api'
import { useActiveWorkspaceId } from '@/hooks/useActiveWorkspaceId'
import { docIconFor, formatBytes } from '@/lib/doc-attachments'
import {
  deleteSubjectFile,
  downloadSubjectFileUrl,
  listSubjectFiles,
  restoreSubjectFile,
} from '@/lib/file-library-api'
import { getTextbookCatalog, type TextbookCatalog } from '@/lib/notebook-api'
import { notify } from '@/lib/notifications'
import { textbookReferenceLabel } from '@/lib/textbook-catalog'
import { Tooltip } from '@/shared/ui/Tooltip'
import { SubjectFileDialog } from './SubjectFileDialog'

const PAGE_SIZE = 30
const ROW_ACTION =
  'inline-flex size-9 shrink-0 items-center justify-center rounded-lg text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]'

export function SubjectFilesSection() {
  const { t, i18n } = useTranslation()
  const workspaceId = useActiveWorkspaceId()
  const [subject, setSubject] = useState('')
  const [search, setSearch] = useState('')
  const [offset, setOffset] = useState(0)
  const [revision, setRevision] = useState(0)
  const query = useDeferredValue(search.trim())
  const requestKey = JSON.stringify([workspaceId, subject, query, offset, revision])
  const [result, setResult] = useState<{
    key: string
    catalog?: LibraryCatalog
    error?: string
  }>()
  const [textbookCatalog, setTextbookCatalog] = useState<TextbookCatalog | null>(null)
  const [form, setForm] = useState<{ file?: LibraryFile } | null>(null)
  const [deleting, setDeleting] = useState<LibraryFile | null>(null)
  const [removed, setRemoved] = useState<LibraryFile | null>(null)
  const [removalBusy, setRemovalBusy] = useState(false)
  const locale = i18n.resolvedLanguage ?? i18n.language ?? 'en'
  const date = useMemo(() => new Intl.DateTimeFormat(locale, { dateStyle: 'medium' }), [locale])
  const number = useMemo(() => new Intl.NumberFormat(locale), [locale])

  useEffect(() => {
    const controller = new AbortController()
    listSubjectFiles({
      workspaceId,
      subject,
      query,
      offset,
      limit: PAGE_SIZE,
      signal: controller.signal,
    })
      .then(catalog => {
        if (!controller.signal.aborted) setResult({ key: requestKey, catalog })
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted) {
          setResult(previous => ({
            key: requestKey,
            catalog: previous?.catalog,
            error: error.message,
          }))
        }
      })
    return () => controller.abort()
  }, [workspaceId, subject, query, offset, requestKey])

  useEffect(() => {
    const controller = new AbortController()
    getTextbookCatalog(controller.signal)
      .then(catalog => {
        if (!controller.signal.aborted) setTextbookCatalog(catalog)
      })
      .catch(() => {
        if (!controller.signal.aborted) setTextbookCatalog(null)
      })
    return () => controller.abort()
  }, [])

  const catalog = result?.catalog
  const current = result?.key === requestKey ? result : undefined
  const page = current?.error || query !== search.trim() ? undefined : current?.catalog
  const subjects = (catalog?.subjects ?? []).map(item => ({
    ...item,
    label: locale.startsWith('zh') ? item.zh : t(item.en),
  }))
  const filters = [{ id: '', label: t('All files'), count: catalog?.total ?? 0 }, ...subjects]
  const subjectName = (id: string) => filters.find(item => item.id === id)?.label ?? id
  const reload = () => setRevision(value => value + 1)

  function chooseSubject(value: string) {
    setSubject(value)
    setOffset(0)
  }

  async function removeFile() {
    if (!deleting || removalBusy) return
    setRemovalBusy(true)
    try {
      await deleteSubjectFile(deleting.id, workspaceId)
      setRemoved(deleting)
      setDeleting(null)
      reload()
    } catch (error) {
      notify(error instanceof Error ? t(error.message) : t('Could not delete the file.'), {
        tone: 'error',
      })
    } finally {
      setRemovalBusy(false)
    }
  }

  async function undoRemoval() {
    if (!removed || removalBusy) return
    setRemovalBusy(true)
    try {
      await restoreSubjectFile(removed.id, workspaceId)
      setRemoved(null)
      reload()
    } catch (error) {
      notify(error instanceof Error ? t(error.message) : t('Could not restore the file.'), {
        tone: 'error',
      })
    } finally {
      setRemovalBusy(false)
    }
  }

  return (
    <>
      <PageHeader
        title={t('Subject Files')}
        description={t('Upload, find, and manage files by subject.')}
        icon={FolderOpen}
        action={
          <button
            type="button"
            className={pageActionClass()}
            disabled={!catalog}
            onClick={() => setForm({})}
          >
            <Upload size={16} /> {t('Upload files')}
          </button>
        }
      />
      <div className="grid gap-4 lg:grid-cols-[11.75rem_minmax(0,1fr)] lg:items-start">
        <nav
          aria-label={t('Filter by subject')}
          className="hidden space-y-1 rounded-xl border border-[var(--border)] bg-[var(--card)] p-2 lg:block"
        >
          {filters.map(filter => (
            <button
              key={filter.id}
              type="button"
              aria-pressed={subject === filter.id}
              onClick={() => chooseSubject(filter.id)}
              className={`flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] ${subject === filter.id ? 'bg-[var(--muted)] font-semibold text-[var(--foreground)]' : 'text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]'}`}
            >
              <span className="min-w-0 break-words">{filter.label}</span>
              {catalog && (
                <span className="shrink-0 text-xs tabular-nums">{number.format(filter.count)}</span>
              )}
            </button>
          ))}
        </nav>
        <section
          aria-label={subjectName(subject)}
          className="min-w-0 self-start rounded-xl border border-[var(--border)] bg-[var(--card)]"
        >
          <div className="flex flex-col gap-3 border-b border-[var(--border)] px-3 py-3 sm:flex-row sm:items-center sm:justify-between sm:px-4">
            <select
              aria-label={t('Filter by subject')}
              value={subject}
              onChange={event => chooseSubject(event.target.value)}
              className="min-w-0 rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-sm lg:hidden"
            >
              {filters.map(filter => (
                <option key={filter.id} value={filter.id}>
                  {filter.label}
                </option>
              ))}
            </select>
            <h2 className="hidden min-w-0 break-words text-sm font-semibold lg:block">
              {subjectName(subject)}
            </h2>
            <div className="relative min-w-0 sm:max-w-64 sm:flex-1">
              <Search
                aria-hidden
                size={15}
                className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--muted-foreground)]"
              />
              <input
                type="search"
                aria-label={t('Search by filename')}
                placeholder={t('Search by filename')}
                value={search}
                maxLength={200}
                onChange={event => {
                  setSearch(event.target.value)
                  setOffset(0)
                }}
                className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] py-2 pl-8 pr-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
              />
            </div>
          </div>
          {removed && (
            <div className="flex items-center justify-between gap-3 border-b border-[var(--border)] px-4 py-2 text-sm">
              <p role="status" className="min-w-0 break-words">
                {t('Deleted {{filename}}', { filename: removed.filename })}
              </p>
              <button
                type="button"
                disabled={removalBusy}
                onClick={() => void undoRemoval()}
                className={pageActionClass('secondary')}
              >
                {t('Undo')}
              </button>
            </div>
          )}
          {current?.error ? (
            <div className="space-y-2 p-4 text-sm">
              <p role="alert">
                {t('Could not load subject files.')} {t(current.error)}
              </p>
              <button type="button" className={pageActionClass('secondary')} onClick={reload}>
                {t('Retry')}
              </button>
            </div>
          ) : !page ? (
            <p role="status" className="p-6 text-sm text-[var(--muted-foreground)]">
              {t('Loading...')}
            </p>
          ) : page.files.length === 0 ? (
            <div className="grid justify-items-center gap-2 px-4 py-12 text-center text-sm text-[var(--muted-foreground)]">
              <FolderOpen size={28} aria-hidden />
              <p>{t(query ? 'No files match your search.' : 'No files here yet.')}</p>
            </div>
          ) : (
            <>
              <ul aria-label={t('Files')} className="divide-y divide-[var(--border)]">
                {page.files.map(file => {
                  const { Icon, tint } = docIconFor(file.filename)
                  return (
                    <li
                      key={file.id}
                      className="flex flex-wrap items-center gap-1 px-3 py-2.5 sm:flex-nowrap sm:gap-3 sm:px-4"
                    >
                      <div className="flex min-w-0 flex-[1_1_10rem] items-center gap-3">
                        <span
                          className={`grid size-9 shrink-0 place-items-center rounded-lg bg-[var(--muted)] ${tint}`}
                          aria-hidden
                        >
                          <Icon size={17} />
                        </span>
                        <div className="min-w-0">
                          <p className="break-words text-sm font-medium [overflow-wrap:anywhere]">
                            {file.filename}
                          </p>
                          <div className="mt-0.5 flex flex-wrap items-center gap-x-3 text-xs text-[var(--muted-foreground)]">
                            {!subject && <span>{subjectName(file.subject)}</span>}
                            {file.textbook_section_id && (
                              <span className="inline-flex min-w-0 items-center gap-1">
                                <BookOpen size={11} aria-hidden />
                                <span className="break-words">
                                  {textbookReferenceLabel(
                                    textbookCatalog,
                                    file.textbook_section_id
                                  ) || file.textbook_section_id}
                                </span>
                              </span>
                            )}
                            <span>{formatBytes(file.size_bytes)}</span>
                            <time dateTime={new Date(file.created_at * 1000).toISOString()}>
                              {date.format(file.created_at * 1000)}
                            </time>
                          </div>
                        </div>
                      </div>
                      <div className="ml-auto flex shrink-0 items-center">
                        <Tooltip label={t('Download')} side="top">
                          <a
                            href={downloadSubjectFileUrl(file.id, workspaceId)}
                            download
                            className={ROW_ACTION}
                            aria-label={t('Download {{filename}}', { filename: file.filename })}
                          >
                            <Download size={17} />
                          </a>
                        </Tooltip>
                        <Tooltip label={t('Edit')} side="top">
                          <button
                            type="button"
                            className={ROW_ACTION}
                            onClick={() => setForm({ file })}
                            aria-label={t('Edit {{filename}}', { filename: file.filename })}
                          >
                            <Pencil size={16} />
                          </button>
                        </Tooltip>
                        <Tooltip label={t('Delete')} side="top">
                          <button
                            type="button"
                            className={ROW_ACTION}
                            onClick={() => setDeleting(file)}
                            aria-label={t('Delete {{filename}}', { filename: file.filename })}
                          >
                            <Trash2 size={16} />
                          </button>
                        </Tooltip>
                      </div>
                    </li>
                  )
                })}
              </ul>
              {page.matches > PAGE_SIZE && (
                <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border)] px-4 py-3 text-sm">
                  <span className="text-xs tabular-nums text-[var(--muted-foreground)]">
                    {t('{{first}}–{{last}} of {{total}}', {
                      first: number.format(page.offset + 1),
                      last: number.format(page.offset + page.files.length),
                      total: number.format(page.matches),
                    })}
                  </span>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      className={pageActionClass('secondary')}
                      disabled={page.offset === 0}
                      onClick={() => setOffset(Math.max(0, page.offset - PAGE_SIZE))}
                    >
                      {t('Previous page')}
                    </button>
                    <button
                      type="button"
                      className={pageActionClass('secondary')}
                      disabled={page.offset + page.files.length >= page.matches}
                      onClick={() => setOffset(page.offset + PAGE_SIZE)}
                    >
                      {t('Next page')}
                    </button>
                  </div>
                </div>
              )}
            </>
          )}
        </section>
      </div>
      {form && catalog && (
        <SubjectFileDialog
          file={form.file}
          subjects={subjects}
          textbookCatalog={textbookCatalog}
          initialSubject={subject || subjects[0]?.id || ''}
          maxUploadBytes={catalog.max_upload_bytes}
          workspaceId={workspaceId}
          onClose={() => setForm(null)}
          onSaved={(uploadedSubject, done) => {
            if (uploadedSubject !== undefined) {
              chooseSubject(uploadedSubject)
              setSearch('')
            }
            reload()
            if (done) setForm(null)
          }}
        />
      )}
      <ConfirmDialog
        open={Boolean(deleting)}
        title={t('Delete file')}
        confirmLabel={t('Delete')}
        tone="danger"
        busy={removalBusy}
        onCancel={() => setDeleting(null)}
        onConfirm={() => void removeFile()}
      >
        <p className="[overflow-wrap:anywhere]">
          {t('Delete {{filename}} from Subject Files?', { filename: deleting?.filename })}
        </p>
      </ConfirmDialog>
    </>
  )
}
