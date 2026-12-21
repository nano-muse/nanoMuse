/**
 * Which sign-in methods the relay's `GET /v1/config` leaves on. The relay sends
 * `login_methods` as booleans; an older relay without the field keeps every method on
 * (`undefined !== false`). Shared by the onboarding flow and the Settings sign-in form so
 * both hide a switched-off method the same way.
 */
export interface LoginMethods {
  password: boolean
  code: boolean
}

export type SignInView = 'identifier' | 'code' | 'password'

export interface LoginMethodsConfig {
  login_methods?: { password?: boolean; phone_code?: boolean; email_code?: boolean }
}

/** The relay's switches as the client uses them. */
export function loginMethods(config: LoginMethodsConfig | undefined): LoginMethods {
  return {
    password: config?.login_methods?.password !== false,
    code: config?.login_methods?.phone_code !== false || config?.login_methods?.email_code !== false,
  }
}

/** Whether any sign-in method is on. */
export function hasLoginMethod(methods: LoginMethods): boolean {
  return methods.password || methods.code
}

/** Where the identifier form goes on submit: send a code, skip to the password, or nowhere. */
export function identifierSubmitView(methods: LoginMethods): 'code' | 'password' | null {
  if (methods.code) return 'code'
  if (methods.password) return 'password'
  return null
}

/**
 * A view whose method turned off while it was open falls back to one that can still
 * work: the code screen can keep the entered address and ask for the password instead,
 * while the password screen goes back to the identifier so a code is only sent when the
 * person submits it.
 */
export function resolveSignInView(view: SignInView | null, methods: LoginMethods): SignInView | null {
  if (view === 'code' && !methods.code) return methods.password ? 'password' : 'identifier'
  if (view === 'password' && !methods.password) return 'identifier'
  return view
}
