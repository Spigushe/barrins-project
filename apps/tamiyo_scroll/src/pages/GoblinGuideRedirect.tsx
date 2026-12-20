import { useEffect } from 'react'
import { Navigate, useLocation, useSearchParams } from 'react-router-dom'
import { useIdentity } from '@barrins/goblin-guide'
import { SessionBootSplash } from '@/components/layout/SessionBootSplash'
import { GOBLIN_GUIDE_URL } from '@/config'
import { leaveTo } from '@/lib/navigation'

/** Key of this app's row in identity's `applications` table. */
const APPLICATION_KEY = 'tamiyo_scroll'

/**
 * Only follow a `?next=` that is a same-origin path (not a protocol-relative
 * URL) — needed for the local `<Navigate>` below. On the way out, identity
 * applies its own rule to `next` anyway, since it builds the redirect back
 * here itself.
 */
function safeNext(next: string | null): string | null {
  return next !== null && next.startsWith('/') && !next.startsWith('//') ? next : null
}

/** Goblin Guide's `/sso` for this app, returning to `next` once signed in. */
function goblinGuideSignInUrl(next: string | null): string {
  const url = new URL('/sso', GOBLIN_GUIDE_URL)
  url.searchParams.set('app', APPLICATION_KEY)
  if (next !== null) url.searchParams.set('next', next)
  return url.toString()
}

function Leave({ to }: { to: string }) {
  useEffect(() => {
    leaveTo(to)
  }, [to])
  return <SessionBootSplash />
}

/**
 * `/login`, `/signup`, `/forgot-password` (ADR-21 phase 2): Tamiyo Scroll no
 * longer renders a credential form. A signed-out visitor is sent, silently, to
 * Goblin Guide's `/sso`, which signs them in (or lets them create an account or
 * reset a password) and sends them back here, to `?next=` if given; the
 * cookie-mode bootstrap then restores the session (ADR-18). A visitor who is
 * already signed in goes straight to `next`.
 */
export function SignInRedirect() {
  const [searchParams] = useSearchParams()
  const { isAuthenticated, isBootstrapping } = useIdentity()
  const next = safeNext(searchParams.get('next'))

  if (isBootstrapping) return <SessionBootSplash />
  if (isAuthenticated) return <Navigate to={next ?? '/'} replace />
  return <Leave to={goblinGuideSignInUrl(next)} />
}

/**
 * `/verify-email` and `/reset-password`: links sent by e-mail before phase 2
 * pointed here, with `?email=…&code=…`. Goblin Guide has the same two routes,
 * so the link is forwarded there unchanged — query included — whatever the
 * session state.
 */
export function GoblinGuidePathRedirect() {
  const location = useLocation()
  const url = new URL(location.pathname, GOBLIN_GUIDE_URL)
  url.search = location.search
  return <Leave to={url.toString()} />
}
