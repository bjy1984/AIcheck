/**
 * 报告、归档包、证据包、归档资料的下载。
 *
 * 后端记的是对象存储的内部地址（minio://exports/…），浏览器打不开；原来页面拿到它之后
 * 只弹一条绿色的「下载地址已生成：minio://…」，文件从来没下来过（2026-12-23 审计第 3 批 P0-2）。
 * 现在每次下载都先按编号换一个 30 分钟有效的签名地址，再把文件取回来存到本地。
 */
import { getAicheckErrorMessage } from '@/utils/aicheckError'

export type SignedFile = { url: string; fileName?: string }
export type SignedDownloadDeps = {
  /** 按导出任务或归档资料的编号换签名地址。 */
  sign: (fileId: string) => Promise<{ data: SignedFile } | undefined>
  /** 本机存储模式：文件在 /api/ 后面，要带登录凭证去取。 */
  fetchApiBlob: (url: string) => Promise<{ data: Blob }>
  fetchBlob?: (url: string) => Promise<Response>
  origin?: string
  save?: (url: string, fileName: string) => void
}

export type DownloadTarget = 'api' | 'same-origin' | 'cross-origin' | 'unsupported'

/** 这个地址浏览器能不能取、该怎么取。 */
export const downloadTargetOf = (url: string, origin: string): DownloadTarget => {
  if (url.startsWith('/api/')) return 'api'
  if (!/^https?:\/\//i.test(url)) return 'unsupported'
  return new URL(url).origin === origin ? 'same-origin' : 'cross-origin'
}

const saveByAnchor = (url: string, fileName: string) => {
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = fileName
  anchor.rel = 'noopener'
  document.body.append(anchor)
  anchor.click()
  anchor.remove()
}

/**
 * 下载一份文件；失败时抛出能直接给用户看的说明。
 * 同源地址先取回来核对再存：代理没转发时，网站会回一张 200 的首页，
 * 直接存就成了一个打不开的「报告.pdf」。
 */
export const downloadSignedFile = async (
  fileId: string,
  fallbackName: string,
  deps: SignedDownloadDeps
): Promise<void> => {
  const save = deps.save || saveByAnchor
  let signed: SignedFile | undefined
  try {
    signed = (await deps.sign(fileId))?.data
  } catch (error) {
    throw new Error(getAicheckErrorMessage(error, '没有拿到下载地址，请刷新后重试。'))
  }
  const url = String(signed?.url || '')
  const fileName = signed?.fileName || fallbackName
  const target = downloadTargetOf(url, deps.origin ?? window.location.origin)
  if (target === 'unsupported') throw new Error('这个文件的下载地址打不开，请联系管理员。')
  if (target === 'cross-origin') {
    save(url, fileName)
    return
  }
  let blob: Blob
  if (target === 'api') {
    try {
      blob = (await deps.fetchApiBlob(url)).data
    } catch (error) {
      throw new Error(getAicheckErrorMessage(error, '文件没有下载成功，请重试。'))
    }
  } else {
    let response: Response
    try {
      response = await (deps.fetchBlob || fetch)(url)
    } catch {
      throw new Error('文件没有下载成功，请检查网络后重试。')
    }
    if (!response.ok) throw new Error(`文件没有下载成功（${response.status}），请重新点一次下载。`)
    blob = await response.blob()
    if (/text\/html/i.test(blob.type) && !/\.html?$/i.test(fileName)) {
      throw new Error('服务器没有返回文件，请联系管理员检查下载服务。')
    }
  }
  const objectUrl = URL.createObjectURL(blob)
  save(objectUrl, fileName)
  // 立刻释放会让部分浏览器存出空文件
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 60_000)
}
