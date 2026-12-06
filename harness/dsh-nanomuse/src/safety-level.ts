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
