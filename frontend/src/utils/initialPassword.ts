/**
 * 随机初始密码：每个账号一个，管理员抄给对方。
 *
 * 不再有写死的预设密码。
 * 去掉 0/o、1/l/i：电话里念、手机上抄不会错。
 */
const ALPHABET = 'abcdefghjkmnpqrstuvwxyz23456789'

export const randomInitialPassword = (length = 10) => {
  // 只取能整除的那一段，避免靠前的字符出现得更多
  const limit = 256 - (256 % ALPHABET.length)
  let result = ''
  while (result.length < length) {
    for (const byte of crypto.getRandomValues(new Uint8Array(length))) {
      if (byte < limit && result.length < length) result += ALPHABET[byte % ALPHABET.length]
    }
  }
  return result
}
