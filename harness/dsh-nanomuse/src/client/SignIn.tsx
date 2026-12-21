/**
 * The sign-in form in Settings → Account (phone number or e-mail → six-digit
 * code, or the account's password as the other way), the same steps the
 * first run walks through full-window. The host does the talking to the relay;
 * this only holds the form.
 */
import { Button, Input } from '@deepseek-ai/dsh-client-ui-primitives'
import { createElement as h, useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { useCloudConfig } from './AccountPage.tsx'
import { call, column, errorStyle, muted, row, type CloudStatus, type Translate, failureText } from './api.ts'
import { hasLoginMethod, identifierSubmitView, loginMethods, resolveSignInView, type SignInView } from './login-methods.ts'

export interface SignInProps {
  t: Translate
  onSignedIn(status: CloudStatus): void
  /** Rendered under the form (the relay line, a "later" button…). */
  footer?: ReactNode
  /** The primary button takes the whole row (the welcome dialog). */
  wide?: boolean
}

export function SignIn({ t, onSignedIn, footer, wide = false }: SignInProps): ReactNode {
  const [step, setStep] = useState<SignInView>('identifier')
  const [identifier, setIdentifier] = useState('')
  const [code, setCode] = useState('')
  const [password, setPassword] = useState('')
  // A friend's invite code, as on the phone: optional, typed with the six-digit code; the relay
  // credits both when it is the first sign-in. Shown folded; a tap opens the field.
  const [invite, setInvite] = useState('')
  const [inviteOpen, setInviteOpen] = useState(false)
  const config = useCloudConfig()
  const methods = loginMethods(config)
  const [busy, setBusy] = useState(false)
  const [resent, setResent] = useState(false)
  const [cooldown, setCooldown] = useState(0)
  const [error, setError] = useState<string | undefined>()

  useEffect(() => {
    if (cooldown <= 0) return
    const timer = window.setTimeout(() => setCooldown((s) => Math.max(0, s - 1)), 1000)
    return () => window.clearTimeout(timer)
  }, [cooldown])

  const run = async (work: () => Promise<void>) => {
    setBusy(true)
    setError(undefined)
    try {
      await work()
    } catch (err: unknown) {
      setError(failureText(t, err))
    } finally {
      setBusy(false)
    }
  }

  const sendCode = (event?: FormEvent) => {
    event?.preventDefault()
    const next = identifierSubmitView(methods)
    if (next !== 'code') {
      setError(undefined)
      if (next) setStep(next)
      return
    }
    void run(async () => {
      await call('code', { identifier: identifier.trim() })
      setCode('')
      setCooldown(60)
      setStep('code')
    })
  }
  const resend = () => {
    if (cooldown > 0) return
    void run(async () => {
      await call('code', { identifier: identifier.trim() })
      setCooldown(60)
      setResent(true)
      window.setTimeout(() => setResent(false), 4000)
    })
  }

  const signIn = (event: FormEvent) => {
    event.preventDefault()
    void run(async () => {
      try {
        const status = await call<CloudStatus>('verify', { identifier: identifier.trim(), code: code.trim(), invite: invite.trim().toUpperCase() })
        setCode('')
        onSignedIn(status)
      } catch (err: unknown) {
        setCode('')
        throw err
      }
    })
  }

  const login = (event: FormEvent) => {
    event.preventDefault()
    void run(async () => {
      const status = await call<CloudStatus>('login', { identifier: identifier.trim(), password })
      setPassword('')
      onSignedIn(status)
    })
  }

  const primary = { variant: 'primary' as const, size: 'md' as const, type: 'submit' as const, style: wide ? { width: '100%' } : undefined }
  const back = () => { setStep('identifier'); setError(undefined); setCode(''); setPassword(''); setCooldown(0) }
  const view = resolveSignInView(step, methods)

  if (!hasLoginMethod(methods)) {
    return h('div', { style: column },
      h('div', { style: errorStyle, role: 'alert' }, t('errNoLoginMethod')),
      footer)
  }

  if (view === 'code') {
    return h('form', { style: column, onSubmit: signIn },
      h('div', { style: muted },
        t('codeSentTo', { identifier: identifier.trim() }), ' ',
        h('button', { type: 'button', className: 'nm-ob-link nm-inline', disabled: busy || cooldown > 0, onClick: resend },
          resent ? t('obResent') : cooldown > 0 ? `${t('obResend')} (${cooldown}s)` : t('obResend'))),
      h(Input, { value: code, onChange: (e: FormEvent<HTMLInputElement>) => setCode(e.currentTarget.value.normalize('NFKC').replace(/\D/g, '').slice(0, 6)), placeholder: t('code'), inputMode: 'numeric', autoComplete: 'one-time-code', maxLength: 6, autoFocus: true, 'aria-label': t('code') }),
      inviteOpen
        ? h('div', { style: column },
            h(Input, { value: invite, onChange: (e: FormEvent<HTMLInputElement>) => setInvite(e.currentTarget.value.replace(/[^0-9a-zA-Z-]/g, '').slice(0, 16)), placeholder: t('obInviteCode'), autoComplete: 'off', autoCapitalize: 'characters', 'aria-label': t('obInviteCode') }),
            h('div', { style: muted }, t('obInviteHint', { bonus: config.invitee_bonus_cny ?? 5 })))
        : h('div', null, h('button', { type: 'button', className: 'nm-ob-link nm-inline', disabled: busy, onClick: () => setInviteOpen(true) }, t('obHaveInvite'))),
      error ? h('div', { style: errorStyle, role: 'alert' }, error) : null,
      h('div', { style: row },
        h(Button, { ...primary, disabled: busy || code.trim().length !== 6 }, busy ? t('signingIn') : t('signIn')),
        methods.password
          ? h(Button, { variant: 'ghost', size: 'md', type: 'button', disabled: busy, onClick: () => { setStep('password'); setError(undefined) } }, t('obOtherWay'))
          : null,
        h(Button, { variant: 'ghost', size: 'md', type: 'button', disabled: busy, onClick: back }, t('back'))),
      footer)
  }

  if (view === 'password') {
    return h('form', { style: column, onSubmit: login },
      h('div', { style: muted }, identifier.trim()),
      h(Input, { value: password, type: 'password', onChange: (e: FormEvent<HTMLInputElement>) => setPassword(e.currentTarget.value), placeholder: t('obPassword'), autoComplete: 'current-password', autoFocus: true, 'aria-label': t('obPassword') }),
      error ? h('div', { style: errorStyle, role: 'alert' }, error) : null,
      h('div', { style: row },
        h(Button, { ...primary, disabled: busy || password.length === 0 }, busy ? t('signingIn') : t('signIn')),
        methods.code
          ? h(Button, { variant: 'ghost', size: 'md', type: 'button', disabled: busy, onClick: () => { setStep('code'); setError(undefined) } }, t('obUseCode'))
          : null,
        h(Button, { variant: 'ghost', size: 'md', type: 'button', disabled: busy, onClick: back }, t('back'))),
      footer)
  }

  return h('form', { style: column, onSubmit: sendCode },
    h(Input, { value: identifier, onChange: (e: FormEvent<HTMLInputElement>) => setIdentifier(e.currentTarget.value), placeholder: t('identifier'), autoComplete: 'username', 'aria-label': t('identifier') }),
    methods.code ? h('div', { style: muted }, t('identifierHint')) : null,
    error ? h('div', { style: errorStyle, role: 'alert' }, error) : null,
    h('div', { style: row },
      h(Button, { ...primary, disabled: busy || identifier.trim().length < 3 }, busy ? t('sending') : methods.code ? t('sendCode') : t('obContinue'))),
    footer)
}
