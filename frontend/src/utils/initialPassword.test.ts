import assert from 'node:assert/strict'

import { randomInitialPassword } from './initialPassword'

const samples = Array.from({ length: 200 }, () => randomInitialPassword())
assert.ok(
  samples.every((item) => /^[a-hjkmnp-z2-9]{10}$/.test(item)),
  '只用不易看错的字符'
)
assert.equal(new Set(samples).size, samples.length, '每次都不同')
