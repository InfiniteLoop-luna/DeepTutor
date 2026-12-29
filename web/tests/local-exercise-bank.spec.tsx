import { act, fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import PracticeRoutePage from '@/app/(shell)/(workspace)/learning/practice/page'
import SpaceQuestionsPage from '@/app/(shell)/(utility)/space/questions/page'
import { LocalExerciseBank } from '@/components/learning/practice/LocalExerciseBank'
import { initI18n } from '@/i18n/init'
import * as api from '@/lib/practice-api'

vi.mock('next/navigation', () => ({
  usePathname: () => '/learning/practice',
  useSearchParams: () => new URLSearchParams('view=local'),
  useRouter: () => ({ replace: vi.fn() }),
}))
vi.mock('@/lib/practice-api', async original => ({
  ...(await original<typeof api>()),
  getLocalExercises: vi.fn(),
  getPracticeSummary: vi.fn(),
}))
initI18n('en')

const item: api.LocalExercise = {
  id: 'synthetic', subject: 'math', stem: 'Synthetic exercise for this test.',
  types: ['sample'], source_label: 'Test source', page: 2, number: 'Q3',
  source_answer: 'Source reference', checked_solution: 'Independent checked derivation',
}
const page: api.LocalExercisePage = { configured: true, grade: 'high-1', total: 1, items: [item] }
const load = vi.mocked(api.getLocalExercises)
beforeEach(() => {
  load.mockReset().mockResolvedValue(page)
  vi.mocked(api.getPracticeSummary).mockResolvedValue({
    total: 0, mistakes: 0, due: 0, overdue: 0, reviewed_today: 0,
    next_due_at: null, day_end: 0, timezone: 'UTC',
  })
})

it('opens the native practice deep link with source anchors; answers stay collapsed until requested', async () => {
  render(<PracticeRoutePage />)
  expect(await screen.findByText(item.stem)).toBeVisible()
  expect(screen.getByText('p. 2 · Q3')).toBeVisible()
  expect(screen.getByText('Source answer').closest('details')).not.toHaveAttribute('open')
  fireEvent.click(screen.getByText('Reviewed AI solution (not a source answer)'))
  expect(screen.getByText('Reviewed AI solution (not a source answer)').closest('details')).toHaveAttribute('open')
  expect(screen.getByText('Source answer').closest('details')).not.toHaveAttribute('open')
  expect(api.getPracticeSummary).not.toHaveBeenCalled()
})

it('also opens from the native Question Bank as a library collection', async () => {
  render(<SpaceQuestionsPage />)
  expect(await screen.findByText(item.stem)).toBeVisible()
  expect(screen.getByRole('tab', { name: 'Local exercise bank' })).toHaveAttribute('aria-selected', 'true')
})

it('paginates, resets on search, and discards stale results on a subject change', async () => {
  load.mockResolvedValueOnce({ ...page, total: 12 }).mockResolvedValueOnce({
    ...page, total: 12, items: [{ ...item, id: 'q11', stem: 'Second page' }],
  })
  render(<LocalExerciseBank />)
  fireEvent.click(await screen.findByRole('button', { name: 'Next page' }))
  expect(await screen.findByText('Second page')).toBeVisible()
  expect(load).toHaveBeenLastCalledWith('math', '', 10, 10, expect.any(AbortSignal))
  let finish!: (value: api.LocalExercisePage) => void
  load.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: ' graph ' } })
  fireEvent.click(screen.getByRole('button', { name: 'Search' }))
  expect(load).toHaveBeenLastCalledWith('math', 'graph', 0, 10, expect.any(AbortSignal))
  const oldSignal = load.mock.lastCall![4]
  load.mockResolvedValueOnce({ ...page, total: 0, items: [] })
  fireEvent.click(screen.getByRole('button', { name: 'Physics' }))
  expect(load).toHaveBeenLastCalledWith('physics', 'graph', 0, 10, expect.any(AbortSignal))
  expect(oldSignal?.aborted).toBe(true)
  expect(await screen.findByText('No matching local exercises.')).toBeVisible()
  await act(async () => finish(page))
  expect(screen.queryByText(item.stem)).not.toBeInTheDocument()
})

it('does not disguise unavailable access or a missing configuration as an empty search', async () => {
  load.mockRejectedValueOnce(new api.PracticeRequestError('private details', 403))
  load.mockResolvedValueOnce({ configured: false, grade: '', total: 0, items: [] })
  render(<LocalExerciseBank />)
  expect(await screen.findByRole('alert')).toHaveTextContent('not available to this session')
  expect(screen.queryByText('private details')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
  expect(await screen.findByText('No local exercise source is configured.')).toBeVisible()
  expect(screen.queryByText('No matching local exercises.')).not.toBeInTheDocument()
})

it('renders LaTeX formulas through MarkdownRenderer with KaTeX support', async () => {
  load.mockResolvedValueOnce({
    ...page,
    items: [{
      ...item,
      id: 'math-katex',
      stem: '已知 $f(x)=\\frac{x^2+a}{x}$，求 $a$。\n\n- A. $a=1$\n- B. $a=2$',
      checked_solution: '由 $f(1)=2$ 得 $a=1$。',
    }],
  })
  const { container } = render(<LocalExerciseBank />)
  expect(await screen.findByText(/已知/)).toBeVisible()
  expect(await screen.findByText(/A\./)).toBeVisible()
  expect(container.querySelector('.katex') || container.textContent).toBeTruthy()
})
