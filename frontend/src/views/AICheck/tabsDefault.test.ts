/**
 * 分页写了 name 却没指定默认页时，Element Plus 一个都不选中，窗口打开是一片空白
 * （2026-12-23 报告详情、无损检测详情、技术后台审计详情都中过）。
 */
import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

const vueFiles = (dir: string): string[] =>
  readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return vueFiles(path)
    return entry.name.endsWith('.vue') ? [path] : []
  })

let checked = 0
const blank: string[] = []
for (const file of vueFiles('src/views')) {
  const source = readFileSync(file, 'utf8')
  for (const match of source.matchAll(/<ElTabs\b[^>]*>/g)) {
    checked += 1
    if (/v-model|model-value|default-value/.test(match[0])) continue
    const firstPane = source.slice(match.index).match(/<ElTabPane\b[^>]*>/)?.[0] ?? ''
    if (/\bname=/.test(firstPane)) {
      blank.push(`${file}:${source.slice(0, match.index).split('\n').length}`)
    }
  }
}

assert.ok(checked > 5, '没有扫到分页，检查的写法可能过期了')
assert.deepEqual(blank, [], '这些分页打开时没有选中任何一页，请加 default-value')
