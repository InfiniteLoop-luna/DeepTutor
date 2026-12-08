import { scopedUrl } from '@/lib/workspace-scope'
import { apiFetch, apiUrl } from '@/lib/api'
import type { ErrorCause, NotebookEntry } from '@/lib/notebook-api'

const ROOT = '/api/question-notebook/practice'
export type PracticeRating = 'again' | 'hard' | 'good' | 'easy'
export type PracticeVerdict = 'correct' | 'partial' | 'incorrect'
export type PracticePriority = 'overdue' | 'stubborn'
export interface PracticeSummary {
  total: number
  mistakes: number
  due: number
  overdue: number
  stubborn_due?: number
  reviewed_today: number
  next_due_at: number | null
  day_end: number
  timezone: string
}
export interface PracticeQueueFilter {
  category_id?: number
  textbook_section_id?: string
  error_cause?: ErrorCause | ''
  difficulty?: string
  priority?: PracticePriority
  limit?: number
}
export interface PracticeRef {
  id: number
  content_workspace_id?: string
  content_workspace_name?: string
}
export interface PracticeQuestion {
  content_workspace_id?: string
  content_workspace_name?: string
  entry: NotebookEntry
  state: { version: number; review_count: number; is_mistake: boolean; due_at: number | null }
}
export type PracticeMetric = 'questions' | 'mistakes' | 'reviews'
export type PracticeCounts = Record<PracticeMetric, number>
export interface PracticeAnalytics {
  timezone: string
  days: number
  start_date: string
  end_date: string
  updated_at: number
  daily: (PracticeCounts & { date: string })[]
  sources: (PracticeCounts & { source: string })[]
  totals: PracticeCounts
}
export const getPracticeAnalytics = (days = 30) =>
  request<PracticeAnalytics>(`/analytics?${params()}&days=${days}`)
export interface ImportPreview {
  token: string | null
  total: number
  valid: number
  errors: { row: number; message: string }[]
  samples: { question: string; question_type: string; correct_answer: string; tags: string[] }[]
}
export class PracticeRequestError extends Error {
  constructor(
    message: string,
    public status: number
  ) {
    super(message)
  }
}
async function request<T>(path: string, init?: RequestInit, workspaceId?: string): Promise<T> {
  const response = await apiFetch(
    apiUrl(workspaceId === undefined ? `${ROOT}${path}` : scopedUrl(`${ROOT}${path}`, workspaceId)),
    { cache: 'no-store', ...init }
  )
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new PracticeRequestError(
      typeof body.detail === 'string' ? body.detail : `Request failed: ${response.status}`,
      response.status
    )
  }
  return response.json() as Promise<T>
}
const json = (body: unknown): RequestInit => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
})
function params(): string {
  return new URLSearchParams({
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC',
  }).toString()
}
export const getPracticeSummary = () => request<PracticeSummary>(`/summary?${params()}`)
export function getPracticeQueue(filter: PracticeQueueFilter = {}) {
  const query = new URLSearchParams(params())
  if (filter.category_id !== undefined) query.set('category_id', String(filter.category_id))
  if (filter.textbook_section_id) query.set('textbook_section_id', filter.textbook_section_id)
  if (filter.error_cause) query.set('error_cause', filter.error_cause)
  if (filter.difficulty) query.set('difficulty', filter.difficulty)
  if (filter.priority) query.set('priority', filter.priority)
  if (filter.limit !== undefined) query.set('limit', String(filter.limit))
  return request<PracticeQuestion[]>(`/queue?${query.toString()}`)
}

export type LocalExerciseSubject = 'math' | 'physics'
export interface LocalExercise {
  id: string
  subject: LocalExerciseSubject
  stem: string
  source_label: string
  page: number
  number: string
  types: string[]
  source_answer: string | null
  checked_solution: string | null
}
export interface LocalExercisePage {
  configured: boolean
  grade: string
  total: number
  items: LocalExercise[]
}
export function getLocalExercises(
  subject: LocalExerciseSubject, q: string, offset: number, limit: number, signal?: AbortSignal
) {
  const query = new URLSearchParams({ subject, q, offset: String(offset), limit: String(limit) })
  return request<LocalExercisePage>(`/local-exercises?${query}`, { signal })
}

export interface SavedPracticeSet {
  id: string
  name: string
  entry_ids: number[]
}
export const listPracticeSets = () => request<SavedPracticeSet[]>('/sets')
export const createPracticeSet = (name: string, entryIds: number[]) =>
  request<SavedPracticeSet>('/sets', json({ name, entry_ids: entryIds }))
export const renamePracticeSet = (id: string, name: string) =>
  request<{ updated: boolean }>(`/sets/${encodeURIComponent(id)}`, {
    ...json({ name }),
    method: 'PATCH',
  })
export const deletePracticeSet = (id: string) =>
  request<{ deleted: boolean }>(`/sets/${encodeURIComponent(id)}`, { method: 'DELETE' })
export interface PracticeAnswerEvaluation {
  correct: boolean | null
  verdict?: PracticeVerdict | null
  matched_blanks?: number
  total_blanks?: number
}
export interface PracticeHints {
  hint_1: string
  hint_2: string
  language: 'zh' | 'en'
  cached: boolean
  updated_at?: number
}
export interface PracticeAnswerImageUpload {
  id?: string
  base64?: string
  url?: string
  filename: string
  mime_type: string
}
export interface UnmasteredVariantCandidate {
  id: number
  variant_tier: string
  difficulty: string
  question_preview: string
}
export const getPracticeQuestion = (id: number, workspaceId?: string) =>
  request<PracticeQuestion>(`/questions/${id}`, undefined, workspaceId)
export const checkPracticeAnswer = (id: number, answer: string, workspaceId?: string) =>
  request<{ correct: boolean | null }>(`/questions/${id}/check`, json({ answer }), workspaceId)
export const evaluatePracticeAnswer = (id: number, answer: string, workspaceId?: string) =>
  request<PracticeAnswerEvaluation>(
    `/questions/${id}/check`,
    json({ answer, include_verdict: true }),
    workspaceId
  )
export const getPracticeHints = (id: number, language: 'zh' | 'en' = 'zh', workspaceId?: string) =>
  request<PracticeHints>(`/questions/${id}/hints`, json({ language }), workspaceId)
export const savePracticeReview = (
  id: number,
  body: {
    request_id: string
    version: number
    rating: PracticeRating
    answer: string
    self_report?: boolean
    hints_used?: number
    verdict?: PracticeVerdict | null
    ai_judgment?: string
    error_causes?: ErrorCause[]
    answer_images?: PracticeAnswerImageUpload[]
  },
  workspaceId?: string
) =>
  request<{
    due_at: number
    correct: boolean | null
    verdict?: string
    rating: PracticeRating
    is_mistake: boolean
    hints_used?: number
    unmastered_variants?: UnmasteredVariantCandidate[]
  }>(`/questions/${id}/review`, json(body), workspaceId)
export function previewPracticeImport(file: File, target: 'bank' | 'mistakes') {
  const data = new FormData()
  data.append('file', file)
  data.append('target', target)
  return request<ImportPreview>('/import/preview', { method: 'POST', body: data })
}
export const commitPracticeImport = (token: string) =>
  request<{ created: number; duplicates: number; updated_mistakes?: number }>('/import/commit', json({ token }))
export async function downloadPracticeTemplate(format: 'csv' | 'xlsx') {
  const response = await apiFetch(apiUrl(`${ROOT}/import/template?format=${format}`))
  if (!response.ok) throw new Error(`Request failed: ${response.status}`)
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `practice-template.${format}`
  anchor.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
