import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { ensureLanguage, initI18n } from '@/i18n/init'
import { DouyinFavorites } from '@/components/learning/practice/DouyinFavorites'
import { candidates, pastedWorks, workUrl } from '@/lib/douyin-favorites'
import * as api from '@/lib/practice-api'

vi.mock('@/lib/practice-api', () => ({
  getDouyinHistory: vi.fn(),
  extractDouyin: vi.fn(),
  syncDouyin: vi.fn(),
  readDouyinFrames: vi.fn(),
}))

const i18n = initI18n('zh')
await ensureLanguage('zh')
await i18n.changeLanguage('zh')
const video_id = '7460000000000000123'
const source: api.DouyinSource = { kind: 'video', video_id, author: '', title: '高二数学导数' }
const draft: api.DouyinClip = {
  status: 'ready',
  question: '求 f(x)=x² 在 1 处的导数',
  derived_answer: '2',
  supplement: '求导后代入 1',
  check: '用定义验算',
  location: '画面 1',
  knowledge_points: ['导数'],
}
const report: api.DouyinReport = {
  applied: false,
  created: 1,
  linked: 0,
  notes: 0,
  skipped: 0,
  excluded: 0,
  issues: [],
  preview: [{ title: source.title, text: draft.question!, action: 'created', answer: '2' }],
}
beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  vi.mocked(api.getDouyinHistory).mockResolvedValue({ works: [], sections: {}, sets: [] })
})

it('reads inert clipboard links, keeps long IDs and filters conflicting grade labels', () => {
  const content =
    '<a href="/video/' +
    video_id +
    '"><img alt="高二数学导数"></a>' +
    '<a href="https://www.douyin.com/note/12?x=4">高二期中考试数学</a>' +
    '<a href="https://www.douyin.com/note/15">初高中数学</a>' +
    '<a href="https://www.douyin.com/video/30">中 考数学</a>' +
    '<a href="https://www.douyin.com.evil.example/video/35">高中数学</a>'
  const rows = pastedWorks(
    '高二数学 ' + workUrl(source) + '\n高中数学 https://www.douyin.com/video/30',
    content
  )
  const result = candidates(rows, new Set(['12']))
  expect(result.works).toEqual([source])
  expect(result.filtered).toBe(2)
  expect(result.skipped).toBe(1)
  const modal = 'https://www.douyin.com/user/self?showTab=collection&modal_id=' + video_id
  expect(candidates(pastedWorks('数学高中考点 ' + modal), new Set()).works[0].video_id).toBe(
    video_id
  )
  expect(candidates(pastedWorks('高、中考数学 ' + modal), new Set()).filtered).toBe(1)
  expect(candidates(pastedWorks(workUrl(source)), new Set(), true).works[0].video_id).toEqual(
    video_id
  )
  expect(candidates([...rows, { ...source, title: '九年级' }], new Set(['12'])).works).toHaveLength(
    0
  )
})

it('keeps drafts editable until the user previews and confirms in the correct workspace', async () => {
  const onImported = vi.fn()
  vi.mocked(api.extractDouyin).mockResolvedValue([draft])
  vi.mocked(api.syncDouyin)
    .mockResolvedValueOnce(report)
    .mockResolvedValueOnce({ ...report, applied: true })
  render(<DouyinFavorites workspaceId="workspace-a" onImported={onImported} />)
  fireEvent.click(await screen.findByText('检查新增收藏'))
  fireEvent.change(screen.getByLabelText('抖音收藏链接'), {
    target: { value: source.title + ' ' + workUrl(source) },
  })
  fireEvent.click(screen.getByText('识别链接并去重'))
  fireEvent.click(screen.getByText('整理'))
  fireEvent.change(screen.getByLabelText('题面、字幕或讲解'), { target: { value: '导数例题' } })
  fireEvent.click(screen.getByText('提炼题目和知识点'))
  expect(await screen.findByDisplayValue(draft.question!)).toBeTruthy()
  expect(api.extractDouyin).toHaveBeenCalledWith(source.title, '导数例题', 'workspace-a')
  fireEvent.click(screen.getByText('预览增量'))
  const confirm = await screen.findByText('确认增量入库')
  expect((confirm as HTMLButtonElement).disabled).toBe(true)
  expect(api.syncDouyin).toHaveBeenCalledWith(
    [{ ...source, stage: '高中数学', items: [draft] }],
    false,
    'workspace-a'
  )
  expect(onImported).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('checkbox'))
  vi.mocked(api.getDouyinHistory).mockResolvedValue({
    works: [
      {
        ...source,
        updated_at: 1,
        notes: [],
        questions: [
          { id: 11, question: draft.question!, knowledge_points: ['求导法则'], location: '图一' },
        ],
      },
    ],
    sections: {},
    sets: [{ id: 'one', name: '高中数学', size: 1 }],
  })
  fireEvent.click(confirm)
  await waitFor(() => expect(screen.getByText(/打开题集/)).toBeTruthy())
  expect(api.syncDouyin).toHaveBeenLastCalledWith(expect.any(Array), true, 'workspace-a')
  expect(onImported).toHaveBeenCalledTimes(1)
  expect(screen.queryByText('移出列表')).toBeNull()
  expect(screen.getByText(/去练习/).closest('a')?.href).toContain('question=11')
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: '求导法则' } })
  expect(screen.getByText(source.title)).toBeTruthy()
})

it('will not open a question editor for middle school works or empty scans', async () => {
  render(<DouyinFavorites workspaceId="" onImported={vi.fn()} />)
  const input = await screen.findByLabelText('抖音收藏链接')
  for (const value of ['中考数学 ' + workUrl(source), 'https://v.douyin.com/incomplete']) {
    fireEvent.change(input, { target: { value } })
    fireEvent.click(screen.getByText('识别链接并去重'))
    expect(screen.queryByText('整理')).toBeNull()
    expect(api.syncDouyin).not.toHaveBeenCalled()
  }
})
