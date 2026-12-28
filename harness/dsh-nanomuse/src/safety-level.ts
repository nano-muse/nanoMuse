export const SAFETY_LEVELS = ['cautious', 'balanced', 'unattended'] as const

export type SafetyLevel = typeof SAFETY_LEVELS[number]

export function isSafetyLevel(value: unknown): value is SafetyLevel {
  return SAFETY_LEVELS.some((level) => level === value)
}

export const UNATTENDED_APPROVAL = 'Unattended mode skipped this action because it needs approval. Continue with authorized actions and report the skipped work.'
export const UNATTENDED_POLICY_REVISION = 1
export const UNATTENDED_HANDS_CAPABILITY = 'x-nanomuse-unattended-hands'
export const UNATTENDED_HANDS_PREFIX = 'local-unattended:'

export function unattendedScreenInput(args: unknown): boolean {
  if (args === null || typeof args !== 'object') return true
  const action = (args as { action?: unknown }).action
  // Window selection and waiting observe the screen. Native input needs a verified
  // destination at dispatch time, which the desktop MCP bridge does not expose here.
  return action !== 'computer_target' && action !== 'wait'
}

export const UNATTENDED_QUESTION = 'Unattended mode does not open question or permission cards. Only use hand_over for a missing sign-in or verification code in a direct local chat. Otherwise continue authorized work and report what was skipped.'

/** A hand-over pauses input. It never grants permission or signs off on an action. */
export function isLoginHandOver(value: unknown): value is string {
  if (typeof value !== 'string' || value.length > 240 || /\p{C}/u.test(value)) return false
  const text = value.normalize('NFKC').toLowerCase().trim().replace(/\s+/g, ' ')
  const compact = text.replace(/(?<=[\u3400-\u9fff]) (?=[\u3400-\u9fff])/gu, '')
  // Ignore mixed requests and steps that would disclose a code in chat.
  if (/权限|授权|批准|审批|同意|付款|支付|交易|转账|汇款|下单|购买|订阅|充值|红包|删除|注销|提交|许可|開啟|开启|允许|授權|權限|審批|允許|轉帳|匯款|刪除|購買|下單/u.test(compact)) return false
  if (/选|選|决定|決定|偏好|补充信息|下载|安装|保存|移除|发布|发送|发给|分享|转发|复制|粘贴到聊天|告诉我|回复|无需|无须|不需要|不用|已(?:经)?登[录錄陆入]/u.test(compact)) return false
  if (/\b(?:permission\w*|authori[sz]\w*|approv\w*|allow|grant|consent|pay\w*|transfer\w*|purchas\w*|checkout|buy|transaction|order|delet\w*|submit|choose|select|preferences?|install|download|send|share|forward|reply|tell me|paste into chat|already (?:logged|signed) in|no (?:login|code) (?:needed|required))\b/.test(text)) return false
  return /登[录錄陆入]|验证码|驗證碼|动态口令|動態口令|双重验证|雙重驗證|两步验证|兩步驗證|二次验证|二次驗證|一次性密码|一次性密碼|\b(?:log[ -]?in|sign[ -]?in|otp|2fa|mfa|captcha|one[ -]time (?:code|password|passcode)|(?:verification|authentication|sms|security) code|two[ -](?:step|factor) (?:verification|authentication))\b/.test(text)
}
