import { scopedUrl } from '@/lib/workspace-scope'
import { apiFetch, apiUrl } from '@/lib/api'
import { browserTimeZone } from '@/lib/datetime'
import type { ErrorCause, NotebookEntry, NotebookEntryFilter, QuestionPartPrompt } from '@/lib/notebook-api'

const ROOT = '/api/question-notebook/practice'
export type PracticeRating = 'again' | 'hard' | 'good' | 'easy'
export type PracticeVerdict = 'correct' | 'partial' | 'incorrect'
export type PracticePriority = 'overdue' | 'stubborn'
export interface ReviewPlan {
  version: number
  desired_retention: number
  daily_new_limit: number | null
  balance: boolean
  verify_stubborn: boolean
  exam_date: string | null
  section_ids: string[]
  timezone: string
}
export interface PracticeSummary {
  plan?: ReviewPlan
  remaining_new?: number | null
  sprint_remaining?: number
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
export interface PracticeQueueCount {
  total: number
  round_count: number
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
export interface PracticeFirstAttemptCoverage {
  total_questions: number
  covered_questions: number
  first_attempt_correct: number
  first_attempt_accuracy: number | null
  unattempted_questions: number
  legacy_overwritten_questions: number
}
export interface PracticeRetention {
  average_retention?: number | null
  retention_count?: number
}
export interface PracticeCurriculumMasteryLink {
  path_id: string
  name: string
  mastered: number
  total: number
  complete: boolean
}
export interface PracticeCurriculumSectionNode extends PracticeRetention {
  id: string
  number: string
  title: string
  total: number
  covered: number
  first_correct: number
  first_attempt_accuracy: number | null
  mistakes: number
  unresolved: number
  due: number
  mastery_topic?: PracticeCurriculumMasteryLink | null
}
export interface PracticeCurriculumChapterNode extends PracticeCurriculumSectionNode {
  volume_title?: string
  sections: PracticeCurriculumSectionNode[]
}
export interface PracticeCurriculumSubjectNode extends PracticeRetention {
  id: string
  title: string
  total: number
  covered: number
  first_correct: number
  first_attempt_accuracy: number | null
  mistakes: number
  unresolved: number
  due: number
  chapters: PracticeCurriculumChapterNode[]
}
export interface PracticeErrorCauseSummary {
  cause: ErrorCause
  count_30d: number
  previous_30d: number
  all_time_questions: number
  share_30d: number
}
export interface PracticeErrorCauseDay {
  date: string
  total: number
  counts: Record<ErrorCause, number>
}
export interface PracticeErrorCauseTrend {
  window_days: number
  start_date: string
  end_date: string
  total_events: number
  unannotated_events: number
  causes: PracticeErrorCauseSummary[]
  daily: PracticeErrorCauseDay[]
}
export interface PracticeStubbornQuestion {
  entry_id: number
  question_preview: string
  question_type: string
  difficulty: string
  textbook_section_id: string
  textbook_section_title: string
  lapses: number
  review_count: number
  resolved: boolean
  due_at: number | null
  error_causes: ErrorCause[]
  has_variant_plan: boolean
}
export interface PracticeAnalytics extends PracticeRetention {
  timezone: string
  days: number
  start_date: string
  end_date: string
  updated_at: number
  daily: (PracticeCounts & { date: string })[]
  sources: (PracticeCounts & { source: string })[]
  totals: PracticeCounts
  first_attempt_coverage?: PracticeFirstAttemptCoverage | null
  unassigned_section_questions?: number
  curriculum_mastery?: PracticeCurriculumSubjectNode[]
  error_cause_trend?: PracticeErrorCauseTrend | null
  stubborn_questions?: PracticeStubbornQuestion[]
}
export interface PracticeMasteryHandoffKnowledgePoint {
  id: string
  name: string
  curriculum_section_id: string
  status: string
}
export interface PracticeMasteryHandoffResponse {
  path_id: string
  name: string
  created: boolean
  curriculum_subject_id: string
  curriculum_node_id: string
  curriculum_title: string
  carried_mistake_ids: number[]
  linked_entry_ids: number[]
  knowledge_points: PracticeMasteryHandoffKnowledgePoint[]
  complete: boolean
  opening_message: string
}
export const launchPracticeMasteryHandoff = (payload: {
  node_id: string
  entry_ids?: number[]
  include_kb?: boolean
}) => request<PracticeMasteryHandoffResponse>('/mastery-handoff', json(payload))
export const getPracticeAnalytics = (days = 30) =>
  request<PracticeAnalytics>(`/analytics?${params()}&days=${days}`)
export type ImportDedupAction =
  | 'auto'
  | 'merge_existing'
  | 'merge_mistake'
  | 'save_as_variant'
  | 'save_new'
export interface ImportDedupMatch {
  entry_id: number
  root_entry_id: number
  question_preview: string
  correct_answer?: string
  match_kind: 'exact' | 'similar'
  similarity: number
  parameters_differ?: boolean
  suggested_action: Exclude<ImportDedupAction, 'auto'>
}
export interface ImportDedupRow {
  index: number
  question: string
  question_type: string
  correct_answer: string
  tags: string[]
  match: ImportDedupMatch
  dedup_action: Exclude<ImportDedupAction, 'auto'>
}
export interface ImportPreview {
  token: string | null
  total: number
  valid: number
  exam?: boolean
  missing_answers?: number
  errors: { row: number; message: string }[]
  samples: {
    question: string
    question_type: string
    correct_answer: string
    options?: Record<string, string>
    tags: string[]
    dedup_match?: ImportDedupMatch | null
  }[]
  dedup_matches?: ImportDedupRow[]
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
    timezone: browserTimeZone(),
  }).toString()
}
export const getPracticeSummary = () => request<PracticeSummary>(`/summary?${params()}`)
export const saveReviewPlan = (plan: ReviewPlan) =>
  request<ReviewPlan>('/plan', { ...json(plan), method: 'PUT' })
function queueParams(filter: PracticeQueueFilter) {
  const query = new URLSearchParams(params())
  if (filter.category_id !== undefined) query.set('category_id', String(filter.category_id))
  if (filter.textbook_section_id) query.set('textbook_section_id', filter.textbook_section_id)
  if (filter.error_cause) query.set('error_cause', filter.error_cause)
  if (filter.difficulty) query.set('difficulty', filter.difficulty)
  if (filter.limit !== undefined) query.set('limit', String(filter.limit))
  return query
}
export function getPracticeQueueCount(filter: PracticeQueueFilter = {}) {
  return request<PracticeQueueCount>(`/queue/count?${queueParams(filter)}`)
}
export function getPracticeQueue(filter: PracticeQueueFilter = {}) {
  const query = queueParams(filter)
  if (filter.priority) query.set('priority', filter.priority)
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
export interface PracticeSetItem {
  entry_id: number
  points: number
}
export interface PracticeSetDetail extends SavedPracticeSet {
  version: number
  duration_minutes: number | null
  blueprint: Record<string, unknown>
  items: (PracticeSetItem & { question: string })[]
}
export interface PracticeSetUpdate {
  name: string
  version: number
  duration_minutes: number | null
  blueprint: Record<string, unknown>
  items: PracticeSetItem[]
}
export type AssemblyType = 'single_choice' | 'multi_choice' | 'fill_blank' | 'short_answer' | 'true_false' | 'multipart'
export interface PracticeBlueprint {
  name: string
  preset: 'weekly' | 'weakness' | 'chapter' | 'custom'
  section_ids?: string[]
  error_causes?: ErrorCause[]
  type_counts?: Partial<Record<AssemblyType, number>>
  count?: number
  difficulty_weights?: Partial<Record<'easy' | 'medium' | 'hard', number>>
  duration_minutes?: number | null
  use_variants?: boolean
  generate_variants?: boolean
}
export interface PracticeAssembly {
  id: string | null
  name: string
  requested: number
  items: (PracticeSetItem & {
    question: string
    question_type: string
    difficulty: string
    is_variant: boolean
  })[]
  missing: number
  missing_types: Record<string, number>
  missing_difficulties: Record<string, number>
  generated_count: number
  warnings: string[]
}
export const assemblePracticeSet = (
  blueprint: PracticeBlueprint, save: boolean, requestId?: string, language = 'zh'
) => request<PracticeAssembly>('/sets/assemble', json({
  blueprint, save, request_id: requestId, timezone: browserTimeZone(), language,
}))
export const listPracticeSets = () => request<SavedPracticeSet[]>('/sets')
export const getPracticeSet = (id: string) =>
  request<PracticeSetDetail>(`/sets/${encodeURIComponent(id)}`)
export interface PracticeWorksheet {
  name: string
  duration_minutes: number | null
  items: (Pick<NotebookEntry, 'id' | 'question' | 'options' | 'correct_answer' | 'explanation' | 'parts'> & {
    points: number
  })[]
}
export const getPracticeWorksheet = (id: string) =>
  request<PracticeWorksheet>(`/sets/${encodeURIComponent(id)}/print`)
export const updatePracticeSet = (id: string, body: PracticeSetUpdate) =>
  request<PracticeSetDetail>(`/sets/${encodeURIComponent(id)}`, { ...json(body), method: 'PUT' })
export const createPracticeSet = (name: string, entryIds: number[]) =>
  request<SavedPracticeSet>('/sets', json({ name, entry_ids: entryIds }))
export const renamePracticeSet = (id: string, name: string) =>
  request<{ updated: boolean }>(`/sets/${encodeURIComponent(id)}`, {
    ...json({ name }),
    method: 'PATCH',
  })
export const deletePracticeSet = (id: string) =>
  request<{ deleted: boolean }>(`/sets/${encodeURIComponent(id)}`, { method: 'DELETE' })
export interface PracticePaperQuestion extends PracticeSetItem {
  shared_stem?: string
  parts?: QuestionPartPrompt[]
  question: string
  question_type: string
  options: Record<string, string>
  multiple_select: boolean
}
export interface PracticePaper {
  id: string
  set_id: string
  name: string
  duration_minutes: number | null
  blueprint: Record<string, unknown>
  items: PracticePaperQuestion[]
}
export interface PracticePaperPage {
  total: number
  items: { id: string; set_id: string; name: string; created_at: number; question_count: number }[]
}
export interface PartResult {
  verdict: PracticeVerdict | null
  points: number
  earned_points: number | null
  correct_answer: string
  explanation: string
}
export interface PracticePaperResult {
  part_results?: PartResult[]
  verdict: PracticeVerdict | null
  correct_answer: string
  explanation: string
  points: number
  earned_points: number | null
  matched_blanks: number
  total_blanks: number
}
export const openPracticePaper = (id: string, version: number, requestId: string, workspaceId: string) =>
  request<PracticePaper>(
    `/sets/${encodeURIComponent(id)}/papers`, json({ version, request_id: requestId }), workspaceId
  )
export const getPracticePaper = (id: string, workspaceId: string) =>
  request<PracticePaper>(`/papers/${encodeURIComponent(id)}`, undefined, workspaceId)
export const listPracticePapers = (offset: number, limit: number, workspaceId: string) =>
  request<PracticePaperPage>(`/papers?offset=${offset}&limit=${limit}`, undefined, workspaceId)
export const checkPracticePaperAnswer = (id: string, entryId: number, answer: string, workspaceId: string) =>
  request<PracticePaperResult>(
    `/papers/${encodeURIComponent(id)}/questions/${entryId}/check`, json({ answer }), workspaceId
  )
export interface PracticeAnswerEvaluation {
  part_results?: PartResult[]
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
export interface PracticeExamAnswer {
  entry_id: number
  answer: string
  flagged: boolean
  answer_images: PracticeAnswerImageUpload[]
}
export type PracticeExamPatch = Pick<PracticeExamAnswer, 'entry_id'> & Partial<PracticeExamAnswer>
export interface PracticeExamQuestion extends PracticePaperQuestion, PracticeExamAnswer {
  result: (PracticePaperResult & { error_causes: ErrorCause[]; feedback?: string }) | null
}
export interface PracticeExam {
  id: string
  set_id: string
  name: string
  duration_minutes: number
  started_at: number
  deadline_at: number
  server_now: number
  submitted_at: number | null
  version: number
  items: PracticeExamQuestion[]
}
export interface PracticeExamPage {
  total: number
  items: (Pick<PracticeExam, 'id' | 'name' | 'started_at' | 'deadline_at' | 'submitted_at'> &
    { question_count: number })[]
}
export const startPracticeExam = (
  setId: string, version: number, requestId: string, durationMinutes: number, workspaceId: string
) => request<PracticeExam>(
  `/sets/${encodeURIComponent(setId)}/exams`,
  json({ version, request_id: requestId, duration_minutes: durationMinutes }), workspaceId
)
export const getPracticeExam = (id: string, workspaceId: string) =>
  request<PracticeExam>(`/exams/${encodeURIComponent(id)}`, undefined, workspaceId)
export const listPracticeExams = (offset: number, limit: number, workspaceId: string) =>
  request<PracticeExamPage>(`/exams?offset=${offset}&limit=${limit}`, undefined, workspaceId)
export const savePracticeExam = (
  id: string, version: number, answers: PracticeExamPatch[], workspaceId: string
) => request<PracticeExam | { version: number; submitted_at: null }>(
  `/exams/${encodeURIComponent(id)}/save?compact=true`, json({ version, answers }), workspaceId
)
export const submitPracticeExam = (
  id: string, version: number, answers: PracticeExamPatch[], workspaceId: string
) => request<PracticeExam>(`/exams/${encodeURIComponent(id)}/submit`, json({ version, answers }), workspaceId)
export const gradeExamQuestion = (
  id: string, entryId: number, earnedPoints: number | number[] | null, language: string, workspaceId: string
) => request<PracticeExam>(
  `/exams/${encodeURIComponent(id)}/questions/${entryId}/grade`,
  json({ earned_points: earnedPoints, language }), workspaceId
)
export const gradePendingExam = (id: string, language: string, workspaceId: string) =>
  request<PracticeExam>(`/exams/${encodeURIComponent(id)}/grade`, json({ language }), workspaceId)
export const addExamMistakes = (id: string, entryIds: number[], workspaceId: string) =>
  request<{ added: number; skipped: number }>(
    `/exams/${encodeURIComponent(id)}/mistakes`, json({ entry_ids: entryIds }), workspaceId
  )
export interface UnmasteredVariantCandidate {
  id: number
  variant_tier: string
  difficulty: string
  question_preview: string
}
export const getPracticeQuestion = (id: number, workspaceId?: string) =>
  request<PracticeQuestion>(`/questions/${id}`, undefined, workspaceId)
export interface BankQuestionInput {
  question: string
  question_type: string
  options: Record<string, string>
  correct_answer: string
  explanation: string
  difficulty: string
  tags: string[]
  updated_at?: number
}
export const createBankQuestion = (payload: BankQuestionInput) =>
  request<NotebookEntry>('/questions', json(payload))
export const updateBankQuestion = (id: number, payload: BankQuestionInput) =>
  request<NotebookEntry>(`/questions/${id}`, { ...json(payload), method: 'PUT' })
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
    transfer?: 'pending' | 'retry_parent' | 'no_variant' | 'passed' | 'failed' | null
    verification_variant?: UnmasteredVariantCandidate | null
  }>(`/questions/${id}/review`, json({ ...body, timezone: browserTimeZone() }), workspaceId)
export function previewPracticeImport(file: File, target: 'bank' | 'mistakes') {
  const data = new FormData()
  data.append('file', file)
  data.append('target', target)
  // Stage only valid rows. The UI still requires explicit consent before a partial commit.
  data.append('skip_invalid', 'true')
  return request<ImportPreview>('/import/preview', { method: 'POST', body: data })
}
export const commitPracticeImport = (
  token: string,
  resolutions?: Record<string, ImportDedupAction>
) =>
  request<{
    created: number
    duplicates: number
    skipped_invalid?: number
    variants?: number
    updated_mistakes?: number
  }>(
    '/import/commit',
    json(
      resolutions && Object.keys(resolutions).length
        ? { token, resolutions }
        : { token }
    )
  )

export type BankExportFormat = 'csv' | 'json' | 'anki'

export async function downloadBankExport(
  format: BankExportFormat,
  filter: NotebookEntryFilter & { entry_ids?: number[] }
) {
  const body = { ...filter, format, limit: undefined, offset: undefined }
  const response = await apiFetch(apiUrl(`${ROOT}/export`), json(body))
  return saveDownload(response, `question-bank.${format === 'anki' ? 'txt' : format}`)
}

export async function downloadPracticeTemplate(format: 'csv' | 'xlsx' | 'json') {
  const response = await apiFetch(apiUrl(`${ROOT}/import/template?format=${format}`))
  return saveDownload(response, `practice-template.${format}`)
}

export type QuestionExportFormat = 'word' | 'latex' | 'anki'
export async function downloadQuestions(
  format: QuestionExportFormat,
  entries: readonly { id: number; points?: number }[],
  name: string,
  language: 'zh' | 'en',
) {
  const response = await apiFetch(apiUrl(`${ROOT}/export`), json({
    format,
    name,
    language,
    items: entries.map(({ id, points }) => ({ entry_id: id, points })),
  }))
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new PracticeRequestError(
      typeof body.detail === 'string' ? body.detail : `Request failed: ${response.status}`,
      response.status
    )
  }
  downloadFile(await response.blob(), format === 'anki' ? 'deeptutor.apkg' : `deeptutor-${format}.zip`)
}

async function saveDownload(response: Response, filename: string) {
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(typeof body.detail === 'string' ? body.detail : `Request failed: ${response.status}`)
  }
  downloadFile(await response.blob(), filename)
}

function downloadFile(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}


// Douyin IDs never pass through a JavaScript number (they often exceed 2^53).
export type DouyinClip = Partial<import('@/contracts/generated/api').SchemaClip> & {
  status: 'ready' | 'note' | 'needs_review'
}
export type DouyinSource = {
  video_id: string
  title: string
  kind: 'video' | 'note'
  author: string
}
export type DouyinWork = DouyinSource & { stage: string; items: DouyinClip[] }
type DouyinRef = { location: string; knowledge_points: string[] }
export type DouyinHistory = {
  works: (DouyinSource & {
    updated_at: number
    questions: (DouyinRef & { id: number; question: string })[]
    notes: (DouyinRef & { summary: string })[]
  })[]
  sets: { id: string; name: string; size: number }[]
  sections: Record<string, string>
}
export type DouyinReport = {
  created: number
  linked: number
  skipped: number
  excluded: number
  notes: number
  applied: boolean
  issues: { title: string; reason: string }[]
  preview: {
    title: string
    text: string
    action: 'created' | 'linked' | 'note'
    answer?: string
    options?: Record<string, string>
    explanation?: string
    knowledge_points?: string[]
  }[]
}
export const getDouyinHistory = (workspaceId: string) =>
  request<DouyinHistory>('/douyin', undefined, workspaceId)
export const syncDouyin = (works: DouyinWork[], apply: boolean, workspaceId: string) =>
  request<DouyinReport>(apply ? '/douyin/sync' : '/douyin/preview', json({ works }), workspaceId)
export const extractDouyin = (title: string, text: string, workspaceId: string) =>
  request<DouyinClip[]>('/douyin/extract', json({ title, text }), workspaceId)
export function readDouyinFrames(files: File[], workspaceId: string) {
  const body = new FormData()
  files.forEach(file => body.append('frames', file))
  return request<{ text: string }>('/douyin/frames', { method: 'POST', body }, workspaceId)
}
