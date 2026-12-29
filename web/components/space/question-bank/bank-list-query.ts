import { ERROR_CAUSE_LABELS, type AssessmentSource, type ErrorCause, type ScoreTrend } from '@/lib/notebook-api'

/** Tag scope and practice status are independent filters in the toolbar. */
export type BankScope =
  | { kind: 'all' | 'uncategorized' }
  | { kind: 'category'; categoryId: number }

export type BankSort = 'recent' | 'oldest'

export interface ReviewFilters {
  source: AssessmentSource | ''
  materialId: string
  scoreTrend: ScoreTrend | ''
  textbookNode?: string
  questionType?: string
  difficulty?: string
  errorCause?: ErrorCause | ''
  familyRootId?: number
  similarToId?: number
  pdfSourceId?: string
  reviewStatus?: 'wrong' | 'unresolved' | 'bookmarked' | ''
}

/**
 * What the question list is showing, as its address says it.
 *
 * Kept in the URL rather than in storage: Back, refresh and the way out of the
 * editor all return to the same list, and a workspace switch — which opens the
 * bare page — cannot carry one workspace's tags or materials into another.
 */
export interface BankListState {
  scope: BankScope
  filters: ReviewFilters
  search: string
  sort: BankSort
  /** Zero-based; the address counts from one. */
  page: number
}

const KEYS = [
  'show', 'tag', 'q', 'source', 'material', 'trend', 'sort', 'page',
  'status', 'textbook', 'question_type', 'difficulty', 'error_cause', 'family', 'similar', 'pdf_source',
]
const STATUSES = ['wrong', 'unresolved', 'bookmarked'] as const
const SOURCES: readonly AssessmentSource[] = [
  'deep_question',
  'mastery_path',
  'immersive_reading',
  'book',
  'chat',
  'partner_chat',
  'import',
  'manual',
]
const TRENDS: readonly ScoreTrend[] = ['new', 'improved', 'declined', 'unchanged']

const positive = (value: string | null) =>
  value && /^[1-9]\d{0,14}$/.test(value) ? Number(value) : null

/** Anything the address gets wrong falls back to the unfiltered list. */
export function readBankList(params: URLSearchParams): BankListState {
  const tag = positive(params.get('tag'))
  const show = params.get('show')
  const status = show === 'uncategorized' ? params.get('status') : show
  const cause = params.get('error_cause')
  const family = positive(params.get('family'))
  return {
    scope: tag ? { kind: 'category', categoryId: tag } : { kind: show === 'uncategorized' ? show : 'all' },
    filters: {
      source: SOURCES.find(source => source === params.get('source')) ?? '',
      materialId: params.get('material') ?? '',
      scoreTrend: TRENDS.find(trend => trend === params.get('trend')) ?? '',
      reviewStatus: STATUSES.find(value => value === status),
      textbookNode: params.get('textbook') || undefined,
      questionType: params.get('question_type') || undefined,
      difficulty: params.get('difficulty') || undefined,
      errorCause: cause && Object.hasOwn(ERROR_CAUSE_LABELS, cause) ? cause as ErrorCause : undefined,
      familyRootId: family ?? undefined,
      similarToId: family ? undefined : positive(params.get('similar')) ?? undefined,
      pdfSourceId: params.get('pdf_source') || undefined,
    },
    search: params.get('q') ?? '',
    sort: params.get('sort') === 'oldest' ? 'oldest' : 'recent',
    page: (positive(params.get('page')) ?? 1) - 1,
  }
}

/** `params` with the list's part of it dropped. */
export function withoutBankList(params: URLSearchParams): URLSearchParams {
  const next = new URLSearchParams(params)
  KEYS.forEach(key => next.delete(key))
  return next
}

/** `params` with the list's part of it replaced; defaults are left out. */
export function writeBankList(params: URLSearchParams, state: BankListState): URLSearchParams {
  const next = withoutBankList(params)
  const { scope, filters } = state
  if (scope.kind === 'category') next.set('tag', String(scope.categoryId))
  else if (scope.kind !== 'all') next.set('show', scope.kind)
  if (filters.reviewStatus) next.set(scope.kind === 'uncategorized' ? 'status' : 'show', filters.reviewStatus)
  if (state.search.trim()) next.set('q', state.search.trim())
  if (filters.source) next.set('source', filters.source)
  if (filters.materialId) next.set('material', filters.materialId)
  if (filters.scoreTrend) next.set('trend', filters.scoreTrend)
  if (filters.textbookNode) next.set('textbook', filters.textbookNode)
  if (filters.questionType) next.set('question_type', filters.questionType)
  if (filters.difficulty) next.set('difficulty', filters.difficulty)
  if (filters.errorCause) next.set('error_cause', filters.errorCause)
  if (filters.familyRootId) next.set('family', String(filters.familyRootId))
  else if (filters.similarToId) next.set('similar', String(filters.similarToId))
  if (filters.pdfSourceId) next.set('pdf_source', filters.pdfSourceId)
  if (state.sort !== 'recent') next.set('sort', state.sort)
  if (state.page > 0) next.set('page', String(state.page + 1))
  return next
}

/** Only the part that brings the learner back to the same list. */
export function bankReturnQuery(params: URLSearchParams): URLSearchParams {
  const next = writeBankList(new URLSearchParams(), readBankList(params))
  if (params.get('view') === 'mistakes') next.set('view', 'mistakes')
  return next
}
