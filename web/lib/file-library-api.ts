import type {
  SchemaLibraryCatalog as LibraryCatalog,
  SchemaLibraryFile as LibraryFile,
  SchemaLibraryFileUpdate as LibraryFileUpdate,
} from '@/contracts/generated/api'
import { scopedUrl } from '@/lib/workspace-scope'
import { requestJson, requestVoid } from '@/shared/api/client'

const LIBRARY = '/files/library'

export function listSubjectFiles({
  workspaceId,
  subject,
  textbookSectionId,
  query,
  limit = 30,
  offset = 0,
  signal,
}: {
  workspaceId?: string
  subject?: string
  textbookSectionId?: string
  query?: string
  limit?: number
  offset?: number
  signal?: AbortSignal
} = {}) {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) })
  if (subject) params.set('subject', subject)
  if (textbookSectionId !== undefined) params.set('textbook_section_id', textbookSectionId)
  if (query) params.set('q', query)
  return requestJson<LibraryCatalog>(scopedUrl(`${LIBRARY}/catalog?${params}`, workspaceId), {
    cache: 'no-store',
    signal,
  })
}

export function uploadSubjectFile(
  file: File,
  subject: string,
  workspaceId: string,
  textbookSectionId = '',
) {
  const form = new FormData()
  form.append('file', file)
  form.append('subject', subject)
  form.append('textbook_section_id', textbookSectionId)
  form.append('mime_type', file.type)
  return requestJson<LibraryFile>(scopedUrl(LIBRARY, workspaceId), {
    method: 'POST',
    body: form,
  })
}

function fileUrl(id: string, workspaceId: string, action = '') {
  return scopedUrl(`${LIBRARY}/${encodeURIComponent(id)}${action}`, workspaceId)
}

export function updateSubjectFile(id: string, changes: LibraryFileUpdate, workspaceId: string) {
  return requestJson<LibraryFile>(fileUrl(id, workspaceId), {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(changes),
  })
}

export function downloadSubjectFileUrl(id: string, workspaceId: string) {
  return fileUrl(id, workspaceId, '/download')
}

export function deleteSubjectFile(id: string, workspaceId: string) {
  return requestVoid(fileUrl(id, workspaceId), { method: 'DELETE' })
}

export function restoreSubjectFile(id: string, workspaceId: string) {
  return requestVoid(fileUrl(id, workspaceId, '/restore'), { method: 'POST' })
}
