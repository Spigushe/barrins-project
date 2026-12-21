import { type CSSProperties, type ReactNode, useCallback, useEffect, useRef } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { IdentityError, useApplications, useSsoAuthorize } from '@barrins/goblin-guide'
import { leaveTo } from './navigation'
import { ShellFrame } from './ShellFrame'

const centered: CSSProperties = {
  minHeight: '100svh',
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'center',
  background: 'var(--color-background)',
  color: 'var(--color-muted-foreground)',
}

const card: CSSProperties = {
  maxWidth: 440,
  margin: '56px auto',
  padding: '28px 30px',
  border: '1px solid var(--color-border)',
  borderRadius: 'var(--radius-card, 12px)',
  display: 'flex',
  flexDirection: 'column',
  gap: 14,
}

const action: CSSProperties = {
  alignSelf: 'flex-start',
  border: '1px solid var(--color-border)',
  background: 'transparent',
  color: 'var(--color-foreground)',
  borderRadius: 'var(--radius-button, 8px)',
  padding: '7px 14px',
  fontSize: 12.5,
  fontWeight: 600,
  cursor: 'pointer',
  fontFamily: 'inherit',
  textDecoration: 'none',
}

function Notice({ title, children }: { title: string; children: ReactNode }) {
  return (
    <ShellFrame>
      <section style={card} aria-labelledby="sso-notice-title">
        <h1 id="sso-notice-title" style={{ fontSize: 17, margin: 0 }}>
          {title}
        </h1>
        {children}
        <Link to="/" style={action}>
          Back to your account
        </Link>
      </section>
    </ShellFrame>
  )
}

/**
 * `/sso?app=<key>&state=<state>` — the Goblin Guide side of the SSO handoff
 * (ADR-21). A gated application's gate sends the browser here; once signed in
 * (`RequireAuth` bounces through `/login?next=` first), this asks identity for
 * a single-use code and follows the redirect identity returns. Whether the
 * user may open the application is decided by identity, never here: a `403`
 * just renders the denial.
 */
export function SsoRoute() {
  const [params] = useSearchParams()
  const appKey = params.get('app') ?? ''
  const state = params.get('state') ?? ''
  const authorize = useSsoAuthorize()
  const { mutate } = authorize
  const applications = useApplications()
  // Each call mints a fresh code: fire once per visit (StrictMode re-runs
  // effects on mount, but keeps this ref).
  const started = useRef(false)
  const linkIsValid = appKey !== '' && state !== ''

  const start = useCallback(() => {
    mutate(
      { applicationKey: appKey, state },
      { onSuccess: ({ redirect_url }) => leaveTo(redirect_url) },
    )
  }, [mutate, appKey, state])

  useEffect(() => {
    if (!linkIsValid || started.current) return
    started.current = true
    start()
  }, [linkIsValid, start])

  if (!linkIsValid) {
    return (
      <Notice title="This sign-in link is incomplete">
        <p style={{ margin: 0, fontSize: 13.5 }}>
          Open the application again from its own address to start over.
        </p>
      </Notice>
    )
  }

  if (authorize.isError) {
    const status = authorize.error instanceof IdentityError ? authorize.error.status : 0
    const appName =
      applications.data?.find((app) => app.key === appKey)?.name ?? 'this application'

    if (status === 403) {
      return (
        <Notice title={`Your account can't open ${appName}`}>
          <p style={{ margin: 0, fontSize: 13.5 }}>
            Access is limited to some account roles. Ask an administrator if you think you
            should have it.
          </p>
        </Notice>
      )
    }
    if (status === 404) {
      return (
        <Notice title="This application isn't available">
          <p style={{ margin: 0, fontSize: 13.5 }}>
            It can't be opened through a Barrin&rsquo;s sign-in right now.
          </p>
        </Notice>
      )
    }
    return (
      <Notice title="Something went wrong">
        <p style={{ margin: 0, fontSize: 13.5 }}>
          We couldn&rsquo;t open {appName}. Try again in a moment.
        </p>
        <button type="button" style={action} onClick={start}>
          Try again
        </button>
      </Notice>
    )
  }

  return (
    <div style={centered}>
      <p style={{ fontSize: 13 }} role="status">
        Opening the application…
      </p>
    </div>
  )
}
