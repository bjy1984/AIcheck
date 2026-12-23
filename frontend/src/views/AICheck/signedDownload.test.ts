import assert from 'node:assert/strict'

import { downloadSignedFile, downloadTargetOf, type SignedDownloadDeps } from './signedDownload'

const ORIGIN = 'http://site.test:8081'
Object.assign(globalThis, { window: { setTimeout: () => 0, location: { origin: ORIGIN } } })
URL.createObjectURL = () => 'blob:saved'

assert.equal(downloadTargetOf('/api/exports/E1/artifact', ORIGIN), 'api')
assert.equal(downloadTargetOf(`${ORIGIN}/exports/P/E1/a.pdf?X-Amz=1`, ORIGIN), 'same-origin')
assert.equal(downloadTargetOf('https://oss.example.com/a.pdf', ORIGIN), 'cross-origin')
assert.equal(downloadTargetOf('minio://exports/P/E1/a.pdf', ORIGIN), 'unsupported')
assert.equal(downloadTargetOf('', ORIGIN), 'unsupported')

type Saved = [url: string, name: string]
const run = async (url: string, options: Partial<SignedDownloadDeps> = {}) => {
  const saved: Saved[] = []
  const signedIds: string[] = []
  const fetched: string[] = []
  const pdf = new Blob(['%PDF-1.7'], { type: 'application/pdf' })
  let error = ''
  await downloadSignedFile('EXP-1', '备用名.pdf', {
    origin: ORIGIN,
    sign: async (id) => {
      signedIds.push(id)
      return { data: { url, fileName: '报告.pdf' } }
    },
    fetchApiBlob: async (target) => {
      fetched.push(`api ${target}`)
      return { data: pdf }
    },
    fetchBlob: async (target) => {
      fetched.push(`plain ${target}`)
      return new Response(pdf, { headers: { 'content-type': 'application/pdf' } })
    },
    save: (target, name) => saved.push([target, name]),
    ...options
  }).catch((reason: Error) => {
    error = reason.message
  })
  return { saved, signedIds, fetched, error }
}

// 签名地址：先取回来核对，再以报告的名字存下来
const signedUrl = `${ORIGIN}/exports/P/E1/a.pdf?X-Amz-Signature=1`
const normal = await run(signedUrl)
assert.deepEqual(normal.signedIds, ['EXP-1'], '按编号现取签名地址')
assert.deepEqual(normal.fetched, [`plain ${signedUrl}`], '签名地址不能带登录凭证去取')
assert.deepEqual(normal.saved, [['blob:saved', '报告.pdf']])

// 本机存储：走带凭证的接口
assert.deepEqual((await run('/api/exports/E1/artifact')).fetched, ['api /api/exports/E1/artifact'])

// 内部地址打不开：必须报错，不能像原来那样弹绿色提示
const internal = await run('minio://exports/P/E1/a.pdf')
assert.deepEqual(internal.saved, [])
assert.match(internal.error, /打不开/)

// 网关没转发：回来的是 200 的网站首页，不能存成「报告.pdf」
const homepage = await run(signedUrl, {
  fetchBlob: async () =>
    new Response(new Blob(['<!doctype html>'], { type: 'text/html' }), {
      headers: { 'content-type': 'text/html' }
    })
})
assert.deepEqual(homepage.saved, [])
assert.match(homepage.error, /没有返回文件/)

// 签名过期、断网、换不到地址
const expired = await run(signedUrl, { fetchBlob: async () => new Response('', { status: 403 }) })
assert.match(expired.error, /403/)
assert.deepEqual(expired.saved, [])
const offline = await run(signedUrl, {
  fetchBlob: async () => {
    throw new TypeError('Failed to fetch')
  }
})
assert.match(offline.error, /网络/)
assert.notEqual((await run('', { sign: async () => undefined })).error, '')

console.log('signedDownload 通过')
