import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { ExamSession } from '@/components/learning/practice/ExamSession'
import { initI18n } from '@/i18n/init'
import type { PracticeExam, PracticeExamPatch } from '@/lib/practice-api'

vi.mock('next/navigation', () => ({ usePathname: () => '/learning/practice' }))
initI18n('en')

const draft: PracticeExam = {
  id: 'exam-a',
  set_id: 'set-a',
  name: 'Quiz A',
  duration_minutes: 20,
  started_at: 1000,
  server_now: 1600,
  deadline_at: 2200,
  submitted_at: null,
  version: 1,
  items: [
    {
      entry_id: 21,
      points: 6,
      question: 'Choose the roots',
      question_type: 'single_choice',
      multiple_select: true,
      options: { A: 'One', B: 'Minus one' },
      answer: '',
      flagged: false,
      answer_images: [],
      result: null,
    },
    {
      entry_id: 17,
      points: 4,
      question: 'Explain your method',
      question_type: 'short_answer',
      multiple_select: false,
      options: {},
      answer: '',
      flagged: false,
      answer_images: [],
      result: null,
    },
  ],
}

function report(exam: PracticeExam): PracticeExam {
  return {
    ...exam,
    submitted_at: 1900,
    items: exam.items.map((item, i) => ({
      ...item,
      result: {
        points: item.points,
        matched_blanks: 0,
        total_blanks: 0,
        verdict: i ? null : 'partial',
        earned_points: i ? null : 3,
        correct_answer: i ? 'Factor first' : 'A,B',
        explanation: i ? '' : 'Both are roots',
        error_causes: i ? [] : ['incomplete_cases'],
      },
    })),
  }
}

type Patch = { answers: PracticeExamPatch[]; version: number }
let exam: PracticeExam
let saves: Patch[]
let submits: Patch[]
function apply(patch: Patch) {
  exam = {
    ...exam,
    version: patch.version + 1,
    items: exam.items.map(row => ({
      ...row,
      ...patch.answers.find(a => a.entry_id === row.entry_id),
    })),
  }
}

beforeEach(() => {
  exam = draft
  saves = []
  submits = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = new URL(String(input), 'http://localhost')
    expect(url.searchParams.get('dt_workspace')).toBe('physics')
    if (url.pathname.endsWith('/exams/exam-a')) return Response.json(exam)
    const patch = JSON.parse(String(init?.body))
    if (url.pathname.endsWith('/exams/exam-a/save')) {
      expect(url.searchParams.get('compact')).toBe('true')
      saves.push(patch)
      apply(patch)
      return Response.json({ version: exam.version, submitted_at: null })
    }
    if (url.pathname.endsWith('/exams/exam-a/submit')) {
      submits.push(patch)
      apply(patch)
      exam = report(exam)
      return Response.json(exam)
    }
    throw new Error('Unexpected request ' + url.pathname)
  })
})
function open() {
  return render(<ExamSession id={draft.id} workspaceId="physics" />)
}
function button(name: string | RegExp) {
  return screen.getByRole('button', { name })
}

it('saves only changed answers and restores selections, flags and the server clock after reopening', async () => {
  const view = open()
  expect(await screen.findByRole('timer')).toHaveTextContent('10:00')
  expect(screen.getByRole('link', { name: 'Back to practice sets' })).toHaveAttribute(
    'href',
    '/space/questions?view=sets&dt_workspace=physics'
  )
  expect(screen.queryByText('Both are roots')).toBeNull()
  fireEvent.click(screen.getByRole('checkbox', { name: /Minus one/ }))
  fireEvent.click(screen.getByRole('checkbox', { name: /One/ }))
  fireEvent.click(button('Flag for review'))
  fireEvent.click(button(/Question 2 · Unanswered/))
  expect(screen.getByText('Explain your method')).toBeVisible()
  await screen.findByText('Saved')
  expect(saves.at(-1)).toEqual({
    version: 2,
    answers: [{ entry_id: 21, answer: 'A,B', flagged: true }],
  })
  view.unmount()
  exam = { ...exam, server_now: 2140 }
  open()
  expect(await screen.findByRole('timer')).toHaveTextContent('01:00')
  expect(button(/Question 2 · Unanswered/)).toHaveAttribute('aria-current', 'step')
  fireEvent.click(button(/Question 1 · Answered · Flag/))
  expect(button('Flag for review')).toHaveAttribute('aria-pressed', 'true')
  expect(screen.getByRole('checkbox', { name: /Minus one/ })).toBeChecked()
  expect(screen.getByRole('checkbox', { name: /One/ })).toBeChecked()
})

it('confirms once and submits the latest draft after a pending save returns its version', async () => {
  open()
  await screen.findByRole('timer')
  let finish!: () => void
  vi.mocked(globalThis.fetch).mockImplementationOnce(async (_, init) => {
    const patch = JSON.parse(String(init?.body))
    apply(patch)
    await new Promise<void>(resolve => {
      finish = resolve
    })
    return Response.json(exam)
  })
  fireEvent.click(screen.getByRole('checkbox', { name: /Minus one/ }))
  fireEvent.click(button('Submit exam'))
  expect(screen.getByText(/Unanswered · 1/)).toBeVisible()
  fireEvent.click(button('Cancel'))
  fireEvent.click(button('Next question'))
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Latest work' } })
  fireEvent.click(button('Submit exam'))
  const submit = button('Confirm submission')
  fireEvent.click(submit)
  fireEvent.click(submit)
  expect(submit).toBeDisabled()
  expect(submits).toHaveLength(0)
  finish()
  expect(await screen.findByText('Both are roots')).toBeVisible()
  expect(submits).toEqual([
    {
      version: 2,
      answers: [{ entry_id: 17, answer: 'Latest work' }],
    },
  ])
  expect(screen.queryByRole('timer')).toBeNull()
  expect(screen.getByText('Latest work')).toBeVisible()
  expect(screen.getByText('Score · 3 / 10')).toBeVisible()
  expect(screen.getByText('Awaiting grading · 1')).toBeVisible()
  expect(screen.getAllByText('Incomplete Cases')).toHaveLength(2)
})

it('shows cause counts, requests batch grading explicitly and retries remaining questions', async () => {
  exam = report(draft)
  open()
  const causes = await screen.findByRole('region', { name: 'Error causes in missed questions' })
  expect(within(causes).getByText('Incomplete Cases')).toBeVisible()
  expect(within(causes).getByText('1 / 1')).toBeVisible()
  expect(globalThis.fetch).toHaveBeenCalledTimes(1)
  const grade = /Grade all pending questions with AI \(1\)/
  vi.mocked(globalThis.fetch).mockImplementationOnce(async (url, init) => {
    expect(String(url)).toContain('/exams/exam-a/grade?dt_workspace=physics')
    expect(JSON.parse(String(init?.body))).toEqual({ language: 'en' })
    return Response.json(exam)
  })
  fireEvent.click(button(grade))
  expect(await screen.findByText(/1 still awaiting grading/)).toBeVisible()
  exam.items[1].result = { ...exam.items[1].result!, earned_points: 1, verdict: 'partial' }
  vi.mocked(globalThis.fetch).mockResolvedValueOnce(Response.json(exam))
  fireEvent.click(button(grade))
  expect(await screen.findByText('Score · 4 / 10')).toBeVisible()
  expect(within(causes).getByText('Unclassified')).toBeVisible()
  expect(within(causes).getAllByText('1 / 2')).toHaveLength(2)
  expect(screen.queryByRole('button', { name: grade })).toBeNull()
  expect(screen.queryByText(/still awaiting grading/)).toBeNull()
})

it('limits handwritten images, saves raw base64 and submits once when a background tab expires', async () => {
  exam = { ...draft, server_now: draft.deadline_at - 4 }
  open()
  await screen.findByRole('timer')
  fireEvent.click(button('Next question'))
  const upload = screen.getByLabelText('Attach handwritten work')
  function file(type: string) {
    return new File([Uint8Array.of(137, 80, 78, 71, 13, 10, 26, 10)], 'work.png', { type })
  }
  fireEvent.change(upload, { target: { files: [file('image/gif')] } })
  expect(screen.getByRole('alert')).toHaveTextContent('JPEG')
  fireEvent.change(upload, {
    target: { files: Array.from({ length: 5 }, () => file('image/png')) },
  })
  await waitFor(() => expect(saves).toHaveLength(1))
  expect(saves[0].answers[0].answer_images).toHaveLength(4)
  expect(saves[0].answers[0].answer_images?.[0]).toMatchObject({
    base64: 'iVBORw0KGgo=',
    mime_type: 'image/png',
    filename: 'work.png',
  })
  expect(button('Attach handwritten work')).toBeDisabled()
  expect(screen.getByText('1 / 2 answered')).toBeVisible()
  fireEvent.click(screen.getAllByRole('button', { name: 'Remove image' })[0])
  await screen.findByText('Saved')
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Last edit' } })
  await screen.findByText('Saved')
  expect(saves.at(-1)?.answers[0]).toEqual({ entry_id: 17, answer: 'Last edit' })
  vi.spyOn(Date, 'now').mockReturnValue(Date.now() + 5000)
  fireEvent(document, new Event('visibilitychange'))
  fireEvent(document, new Event('visibilitychange'))
  await screen.findByText('Both are roots')
  expect(submits).toHaveLength(1)
  expect(submits[0].answers).toEqual([])
  expect(screen.getByText('Last edit')).toBeVisible()
  expect(screen.getAllByAltText('work.png')).toHaveLength(3)
})

it('uses the server report if the deadline passes while a save is in flight', async () => {
  exam = { ...draft, server_now: draft.deadline_at - 3 }
  open()
  await screen.findByRole('timer')
  fireEvent.click(button('Next question'))
  const submitted = { ...report(exam), submitted_at: exam.deadline_at }
  vi.mocked(globalThis.fetch).mockResolvedValueOnce(Response.json(submitted))
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Late answer' } })
  expect(await screen.findByText('Time is up. Your answers are locked.')).toBeVisible()
  expect(screen.queryByText('Late answer')).toBeNull()
  expect(screen.queryByRole('textbox')).toBeNull()
  expect(submits).toHaveLength(0)
})

it('saves a fill-in answer and applies an AI grade with feedback only after explicit grading', async () => {
  exam = {
    ...draft,
    items: [
      { ...draft.items[0], multiple_select: false },
      { ...draft.items[1], question_type: 'fill_blank', question: 'Fill both blanks' },
    ],
  }
  open()
  const answer = await screen.findByRole('radio', { name: /One/ })
  fireEvent.click(answer)
  expect(answer).toBeChecked()
  fireEvent.click(button('Next question'))
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'one, two' } })
  await screen.findByText('Saved')
  expect(exam.items[1].answer).toBe('one, two')
  fireEvent.click(button('Submit exam'))
  fireEvent.click(button('Confirm submission'))
  const grade = await screen.findByRole('button', { name: 'Grade with AI' })
  expect(screen.getByText('one, two')).toBeVisible()
  expect(screen.getByText('Awaiting grading · 1')).toBeVisible()
  exam.items[1].result = {
    ...exam.items[1].result!,
    earned_points: 2.5,
    verdict: 'partial',
    feedback: 'Check the second blank',
  }
  vi.mocked(globalThis.fetch).mockResolvedValueOnce(Response.json(exam))
  fireEvent.click(grade)
  expect(await screen.findByText('Score · 5.5 / 10')).toBeVisible()
  expect(screen.getByText('Check the second blank')).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Grade with AI' })).toBeNull()
})

it('keeps an offline draft for retry and requires reloading after a conflicting update', async () => {
  open()
  await screen.findByRole('timer')
  vi.mocked(globalThis.fetch).mockRejectedValueOnce(new Error('Offline'))
  fireEvent.click(screen.getByRole('checkbox', { name: /One/ }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Offline')
  fireEvent.click(button('Retry'))
  await screen.findByText('Saved')
  expect(saves[0].answers[0].answer).toBe('A')
  vi.mocked(globalThis.fetch).mockResolvedValueOnce(
    Response.json({ detail: 'Stale version' }, { status: 409 })
  )
  fireEvent.click(button('Flag for review'))
  expect(await screen.findByRole('alert')).toHaveTextContent('Stale version')
  expect(button('Submit exam')).toBeDisabled()
  fireEvent.click(button('Reload page'))
  await screen.findByRole('timer')
  fireEvent.click(button(/Question 1 · Answered/))
  expect(button('Flag for review')).toHaveAttribute('aria-pressed', 'false')
  expect(screen.getByRole('checkbox', { name: /One/ })).toBeChecked()
})

it('surfaces the exam image limit and lets a learner remove the rejected photo before retrying', async () => {
  open()
  await screen.findByRole('timer')
  fireEvent.click(button('Next question'))
  vi.mocked(globalThis.fetch).mockResolvedValueOnce(
    Response.json(
      {
        detail: 'All answer images in this exam must total at most 32 MiB',
      },
      { status: 400 }
    )
  )
  const file = new File([Uint8Array.of(255, 216, 255)], 'proof.jpg', { type: 'image/jpeg' })
  fireEvent.change(screen.getByLabelText('Attach handwritten work'), { target: { files: [file] } })
  expect(await screen.findByRole('alert')).toHaveTextContent('32 MiB')
  fireEvent.click(button('Remove image'))
  await screen.findByText('Saved')
  expect(saves).toEqual([{ version: 1, answers: [{ entry_id: 17, answer_images: [] }] }])
  expect(screen.queryByRole('alert')).toBeNull()
})

it('allows self-grading after an AI failure and selectively imports missed questions', async () => {
  exam = report(exam)
  open()
  const input = await screen.findByRole('spinbutton', { name: 'Self-assigned points' })
  fireEvent.change(input, { target: { value: '5' } })
  expect(button('Save')).toBeDisabled()
  const grades: unknown[] = []
  vi.mocked(globalThis.fetch).mockImplementationOnce(async (url, init) => {
    expect(String(url)).toContain('/exams/exam-a/questions/17/grade?dt_workspace=physics')
    grades.push(JSON.parse(String(init?.body)))
    return Response.json({ detail: 'Grader offline' }, { status: 503 })
  })
  fireEvent.click(button('Grade with AI'))
  expect(await screen.findByRole('alert')).toHaveTextContent('Grader offline')
  vi.mocked(globalThis.fetch).mockImplementationOnce(async (_, init) => {
    grades.push(JSON.parse(String(init?.body)))
    exam.items[1].result = { ...exam.items[1].result!, earned_points: 0, verdict: 'incorrect' }
    return Response.json(exam)
  })
  fireEvent.change(input, { target: { value: '0' } })
  fireEvent.click(button('Save'))
  await screen.findByText('Awaiting grading · 0')
  expect(grades).toEqual([
    { earned_points: null, language: 'en' },
    { earned_points: 0, language: 'en' },
  ])
  expect(screen.getByText('Missed questions · 2')).toBeVisible()
  fireEvent.click(screen.getByRole('checkbox', { name: /Select mistakes · Question 1/ }))
  vi.mocked(globalThis.fetch).mockImplementationOnce(async (url, init) => {
    expect(String(url)).toContain('/exams/exam-a/mistakes?dt_workspace=physics')
    expect(JSON.parse(String(init?.body))).toEqual({ entry_ids: [17] })
    return Response.json({ added: 1, skipped: 0 })
  })
  fireEvent.click(button(/Add selected to mistakes \(1\)/))
  expect(await screen.findByRole('status')).toHaveTextContent('Added 1')
  expect(button(/Add selected to mistakes/)).toBeDisabled()
})

it('only asks for scores on pending parts and keeps the objective mark intact', async () => {
  exam = report(draft)
  const question = exam.items[1]
  question.question_type = 'multipart'
  question.shared_stem = 'Mixed question'
  question.parts = [
    { question: 'Find x', question_type: 'fill_blank', points: 1, options: {}, knowledge_points: [], textbook_section_id: '' },
    { question: 'Prove it', question_type: 'short_answer', points: 3, options: {}, knowledge_points: [], textbook_section_id: '' },
  ]
  question.answer = '["4","Sketch"]'
  question.result!.part_results = [
    { points: 1, earned_points: 1, verdict: 'correct', correct_answer: '4', explanation: '' },
    { points: 3, earned_points: null, verdict: null, correct_answer: 'Proof', explanation: '' },
  ]
  open()
  const score = await screen.findByRole('spinbutton', { name: /Part 2/ })
  expect(screen.queryByRole('spinbutton', { name: /Part 1/ })).toBeNull()
  expect(within(screen.getByRole('group', { name: /Part 1/ })).getByText('1 / 1')).toBeVisible()
  expect(screen.getByDisplayValue('Sketch')).toBeDisabled()
  fireEvent.change(score, { target: { value: '4' } })
  expect(button('Save')).toBeDisabled()
  fireEvent.change(score, { target: { value: '2' } })
  vi.mocked(globalThis.fetch).mockImplementationOnce(async (_url, request) => {
    expect(JSON.parse(String(request?.body)).earned_points).toEqual([2])
    question.result!.part_results![1].earned_points = 2
    question.result!.earned_points = 3
    question.result!.verdict = 'partial'
    return Response.json(exam)
  })
  fireEvent.click(button('Save'))
  expect(await screen.findByText('2 / 3')).toBeVisible()
  expect(screen.getByText('Score · 6 / 10')).toBeVisible()
})
