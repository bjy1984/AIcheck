import assert from 'node:assert/strict'

import { getAicheckErrorMessage, recordAicheckBusinessError } from './aicheckError'

const messageOf = (reason: string, message?: string) => {
  const payload = { code: 401, message, data: { reason } }
  recordAicheckBusinessError(payload)
  return getAicheckErrorMessage({ response: { data: payload } }, '操作失败')
}

// AUTH_REQUIRED 以 REQUIRED 结尾，但不是漏填：后端那句话原样显示，不接「补充必填信息」和错误码
assert.equal(messageOf('AUTH_REQUIRED', '账号或密码错误'), '账号或密码错误')
assert.equal(
  messageOf('AUTH_REQUIRED', '登录身份已变化，请重新登录。'),
  '登录身份已变化，请重新登录。'
)
assert.doesNotMatch(messageOf('AUTH_REQUIRED'), /必填/)

// 真的漏填还是照旧提示
assert.match(messageOf('SOME_FIELD_REQUIRED', '资料不完整。'), /请补充必填信息后重试/)
assert.equal(messageOf('CONFLICT', '用户名已存在。'), '用户名已存在。')
