import type { DouyinSource } from './practice-api'

export const FAVORITES = 'https://www.douyin.com/user/self?showTab=collection'
export const workUrl = (work: DouyinSource) =>
  'https://www.douyin.com/' + work.kind + '/' + work.video_id

const junior =
  /(?<!期)中考|初中|初[一二三123]|[七八九789]年[级級]|初高|初升高|小学|小升初|中学通用|中招|中学学业水平考试/
const maths =
  /数学|高数题|函数|数列|解析几何|导数|微积分|求导|圆锥曲线|椭圆|双曲线|抛物线|三角恒等|向量|立体几何|排列组合|二项式|分布列|概率统计|复数|对数|不等式|解三角形|直线与圆|高考压轴/
export function excluded(text: string) {
  const normalized = text.normalize('NFKC').replace(/高中考/g, '高考')
  return junior.test(normalized.replace(/[\s·#_\-、/，,。]+/g, ''))
}

function fromLink(href: string, title: string): DouyinSource | null {
  const match =
    /^(?:https?:\/\/(?:www\.|m\.)?douyin\.com)?\/(video|note)\/(\d{1,24})(?=[/?#\s]|$)/i.exec(href)
  if (!match) {
    if (!/^https?:\/\/(?:www\.)?douyin\.com\/(?:user\/[\w-]+\/?)?\?/i.test(href)) return null
    const id = new URL(href).searchParams.get('modal_id')
    if (!id || !/^\d{1,24}$/.test(id)) return null
    return { video_id: id, kind: 'video', title: title.trim().slice(0, 1000), author: '' }
  }
  return {
    video_id: match[2],
    kind: match[1].toLowerCase() === 'note' ? 'note' : 'video',
    title: title.trim().slice(0, 1000),
    author: '',
  }
}

/** Clipboard markup stays in an inert template. Only plain text and canonical IDs leave it. */
export function pastedWorks(text: string, html = ''): DouyinSource[] {
  const result: DouyinSource[] = []
  if (html) {
    const template = document.createElement('template')
    template.innerHTML = html
    for (const a of template.content.querySelectorAll('a[href]')) {
      const work = fromLink(
        a.getAttribute('href') || '',
        [a.getAttribute('title'), a.querySelector('img')?.getAttribute('alt'), a.textContent]
          .filter(Boolean)
          .join(' ')
      )
      if (work) result.push(work)
    }
  }
  for (const line of text.split(/\r?\n/)) {
    const links =
      line.match(
        /https?:\/\/(?:www\.|m\.)?douyin\.com\/(?:(?:video|note)\/\d+(?:[/?#]\S*)?|(?:user\/[\w-]+\/?)?\?\S+)/gi
      ) ?? []
    for (const url of links) {
      const work = fromLink(url, line.replace(url, ''))
      if (work) result.push(work)
    }
  }
  return result
}

/** Only explicitly opened individual links may have a missing caption. No implicit stage assignment. */
export function candidates(input: unknown[], known: Set<string>, manual = false) {
  const unique = new Map<string, DouyinSource>()
  let skipped = 0,
    filtered = 0
  for (const value of input) {
    if (!value || typeof value !== 'object') continue
    const { video_id, title, kind, author } = value as Partial<DouyinSource>
    if (
      typeof video_id !== 'string' ||
      !/^\d{1,24}$/.test(video_id) ||
      (kind !== 'video' && kind !== 'note') ||
      typeof title !== 'string'
    )
      continue
    const prior = unique.get(video_id)
    if (
      !prior ||
      excluded(title) ||
      (!excluded(prior.title) && title.length > prior.title.length)
    ) {
      unique.set(video_id, {
        video_id,
        kind,
        title: title.slice(0, 1000).trim(),
        author: typeof author === 'string' ? author.trim().slice(0, 100) : '',
      })
    }
  }
  const works = []
  for (const work of unique.values()) {
    if (known.has(work.video_id)) skipped++
    else if (excluded(work.title) || (!(manual && unique.size === 1) && !maths.test(work.title)))
      filtered++
    else works.push(work)
  }
  return { works, skipped, filtered }
}
