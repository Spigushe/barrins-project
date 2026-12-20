import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { IdentityProvider } from '@barrins/goblin-guide'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from './App'
import { leaveTo } from './navigation'

// jsdom can't really navigate away; the SSO route's redirect is asserted here.
vi.mock('./navigation', () => ({ leaveTo: vi.fn() }))

const PAIR = { access_token: 'a', refresh_token: 'r', token_type: 'bearer' }
const PRINCIPAL = {
  id: '11111111-1111-4111-8111-111111111111',
  email: 'alex@example.com',
  username: 'alex_bishop',
  role: 'user',
  is_active: true,
  is_verified: true,
  display_name: 'Alex Bishop',
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

type FetchImpl = (url: string, init?: RequestInit) => Promise<Response>

function renderApp(path: string, fetchImpl: FetchImpl, cookieMode = false) {
  window.history.pushState({}, '', path)
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  // The home page now renders the app directory (ADR-19) alongside the
  // account screen; tests that don't care about it get an empty list.
  const withApps: FetchImpl = async (url, init) => {
    try {
      return await fetchImpl(url, init)
    } catch (err) {
      if (url.endsWith('/api/v1/applications')) return jsonResponse([])
      throw err
    }
  }
  return {
    user: userEvent.setup(),
    ...render(
      <QueryClientProvider client={queryClient}>
        <IdentityProvider
          config={{
            serviceUrl: 'https://identity.test',
            fetchImpl: withApps,
            cookieMode,
          }}
        >
          <App />
        </IdentityProvider>
      </QueryClientProvider>,
    ),
  }
}

describe('<App>', () => {
  it('redirects an unauthenticated visit to / onto the login screen', async () => {
    renderApp('/', vi.fn())
    expect(
      await screen.findByRole('heading', { name: "Barrin's Identity" }),
    ).toBeInTheDocument()
  })

  it('restores a cookie-mode session from the refresh cookie on a fresh load of /', async () => {
    const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith('/api/v1/auth/refresh')) {
        expect(init?.credentials).toBe('include')
        return jsonResponse({ access_token: 'a', token_type: 'bearer' })
      }
      if (url.endsWith('/auth/me')) return jsonResponse(PRINCIPAL)
      throw new Error(`unexpected ${url}`)
    })
    renderApp('/', fetchImpl, true)

    // No login interaction — the session comes straight back from the cookie.
    expect(await screen.findByRole('heading', { name: 'Account' })).toBeInTheDocument()
    expect(screen.getByText('alex_bishop')).toBeInTheDocument()
    expect(window.location.pathname).toBe('/')
  })

  it('sends a cookie-mode visitor with no session to the login screen', async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith('/api/v1/auth/refresh')) return jsonResponse({ detail: 'no' }, 401)
      throw new Error(`unexpected ${url}`)
    })
    renderApp('/', fetchImpl, true)

    expect(
      await screen.findByRole('heading', { name: "Barrin's Identity" }),
    ).toBeInTheDocument()
    expect(window.location.pathname).toBe('/login')
  })

  it('shows the session-expired banner on /login?expired=1', async () => {
    renderApp('/login?expired=1', vi.fn())
    expect(await screen.findByRole('status')).toHaveTextContent('Your session has ended.')
  })

  it('shows the account-deleted banner on /login?deleted=1', async () => {
    renderApp('/login?deleted=1', vi.fn())
    expect(await screen.findByRole('status')).toHaveTextContent(
      'Your account has been deleted.',
    )
  })

  it('bounces an unauthenticated /confirm-email-change to the login screen', async () => {
    renderApp('/confirm-email-change?email=new@example.com&code=123456', vi.fn())
    expect(
      await screen.findByRole('heading', { name: "Barrin's Identity" }),
    ).toBeInTheDocument()
    expect(window.location.pathname).toBe('/login')
    expect(window.location.search).toContain('next=')
  })

  it('bounces an unauthenticated /service-accounts to the login screen with ?next=', async () => {
    renderApp('/service-accounts', vi.fn())
    expect(
      await screen.findByRole('heading', { name: "Barrin's Identity" }),
    ).toBeInTheDocument()
    expect(window.location.pathname).toBe('/login')
    expect(window.location.search).toContain('next=%2Fservice-accounts')
  })

  it('shows the admin service-accounts screen to an admin and the access panel to others', async () => {
    const admin = { ...PRINCIPAL, role: 'admin' }
    const adminFetch = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith('/auth/token')) return jsonResponse(PAIR)
      if (url.endsWith('/auth/me')) return jsonResponse(admin)
      if (url.endsWith('/api/v1/service-accounts') && (init?.method ?? 'GET') === 'GET') {
        return jsonResponse([])
      }
      throw new Error(`unexpected ${url}`)
    })
    const { user } = renderApp('/login?next=/service-accounts', adminFetch)

    await user.type(screen.getByLabelText('Email'), 'root@example.com')
    await user.type(screen.getByLabelText('Password'), 'hunter2hunter2')
    await user.click(screen.getByRole('button', { name: 'Log in' }))

    expect(
      await screen.findByRole('heading', { name: 'New service account' }),
    ).toBeInTheDocument()
    // Admin header offers the toggle back to the account screen.
    expect(screen.getByRole('link', { name: 'Account' })).toBeInTheDocument()
  })

  it('shows the access panel on /service-accounts for a non-admin', async () => {
    const nonAdminFetch = vi.fn(async (url: string) => {
      if (url.endsWith('/auth/token')) return jsonResponse(PAIR)
      if (url.endsWith('/auth/me')) return jsonResponse(PRINCIPAL)
      throw new Error(`unexpected ${url}`)
    })
    const { user } = renderApp('/login?next=/service-accounts', nonAdminFetch)

    await user.type(screen.getByLabelText('Email'), 'alex@example.com')
    await user.type(screen.getByLabelText('Password'), 'hunter2hunter2')
    await user.click(screen.getByRole('button', { name: 'Log in' }))

    expect(
      await screen.findByRole('heading', { name: 'Administrator access required' }),
    ).toBeInTheDocument()
  })

  it('signs in and lands on the account shell', async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith('/auth/token')) return jsonResponse(PAIR)
      if (url.endsWith('/auth/me')) return jsonResponse(PRINCIPAL)
      throw new Error(`unexpected ${url}`)
    })
    const { user } = renderApp('/login', fetchImpl)

    await user.type(screen.getByLabelText('Email'), 'alex@example.com')
    await user.type(screen.getByLabelText('Password'), 'hunter2hunter2')
    await user.click(screen.getByRole('button', { name: 'Log in' }))

    expect(await screen.findByRole('heading', { name: 'Account' })).toBeInTheDocument()
    expect(screen.getByText('alex_bishop')).toBeInTheDocument()
  })

  it('signs in in cookie mode: opt-in header + credentials, no body refresh token', async () => {
    const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith('/auth/token')) {
        expect(new Headers(init?.headers).get('X-Client')).toBe('web')
        expect(init?.credentials).toBe('include')
        // Identity keeps the refresh token in the HttpOnly cookie (ADR-18).
        return jsonResponse({ access_token: 'a', token_type: 'bearer' })
      }
      if (url.endsWith('/auth/me')) {
        expect(init?.credentials).toBe('include')
        return jsonResponse(PRINCIPAL)
      }
      // Fresh load with no cookie: the on-mount restore attempt (ADR-18)
      // comes back 401 and the login form takes over.
      if (url.endsWith('/api/v1/auth/refresh')) return jsonResponse({ detail: 'no' }, 401)
      throw new Error(`unexpected ${url}`)
    })
    const { user } = renderApp('/login', fetchImpl, true)

    await user.type(await screen.findByLabelText('Email'), 'alex@example.com')
    await user.type(screen.getByLabelText('Password'), 'hunter2hunter2')
    await user.click(screen.getByRole('button', { name: 'Log in' }))

    expect(await screen.findByRole('heading', { name: 'Account' })).toBeInTheDocument()
    expect(screen.getByText('alex_bishop')).toBeInTheDocument()
  })

  it('shows the app directory as the home second column, without Goblin Guide itself', async () => {
    const apps = [
      {
        key: 'goblin_guide',
        name: 'Goblin Guide',
        description: 'Account.',
        url: 'https://goblin.test',
        logo_svg: '<svg/>',
        access: 'open',
        min_role: null,
      },
      {
        key: 'tamiyo_scroll',
        name: 'Tamiyo Scroll',
        description: 'Decks.',
        url: 'https://tamiyo.test',
        logo_svg: '<svg/>',
        access: 'open',
        min_role: null,
      },
      {
        key: 'karn_jupyter',
        name: 'Karn Tablets',
        description: 'ML.',
        url: 'https://karn.test',
        logo_svg: '<svg/>',
        access: 'role_denied',
        min_role: 'ml_developer',
      },
    ]
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith('/auth/token')) return jsonResponse(PAIR)
      if (url.endsWith('/auth/me')) return jsonResponse(PRINCIPAL)
      if (url.endsWith('/api/v1/applications')) return jsonResponse(apps)
      throw new Error(`unexpected ${url}`)
    })
    const { user } = renderApp('/login', fetchImpl)

    await user.type(screen.getByLabelText('Email'), 'alex@example.com')
    await user.type(screen.getByLabelText('Password'), 'hunter2hunter2')
    await user.click(screen.getByRole('button', { name: 'Log in' }))

    // Account column and directory column both on the home page.
    expect(await screen.findByRole('heading', { name: 'Account' })).toBeInTheDocument()
    expect(
      await screen.findByRole('heading', { name: 'Barrin’s applications' }),
    ).toBeInTheDocument()
    expect(await screen.findByText('Tamiyo Scroll')).toBeInTheDocument()
    expect(screen.getByText('Needs ml_developer')).toBeInTheDocument()
    expect(screen.queryByText('Goblin Guide')).not.toBeInTheDocument()
  })

  it('opens the signup screen from the login link', async () => {
    const { user } = renderApp('/login', vi.fn())

    await user.click(screen.getByRole('button', { name: 'Create an account' }))

    expect(
      await screen.findByRole('button', { name: 'Create account' }),
    ).toBeInTheDocument()
    expect(screen.getByLabelText('Username')).toBeInTheDocument()
  })

  it('takes a new signup to the verification screen with the email carried over', async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith('/auth/signup')) {
        return jsonResponse(
          { detail: 'check your inbox', verification_required: true, tokens: null },
          201,
        )
      }
      throw new Error(`unexpected ${url}`)
    })
    const { user } = renderApp('/signup', fetchImpl)

    await user.type(screen.getByLabelText('Email'), 'alex@example.com')
    await user.type(screen.getByLabelText('Username'), 'alex_bishop')
    await user.type(screen.getByLabelText('Password'), 'GoblinGuide!23x')
    await user.click(screen.getByRole('button', { name: 'Create account' }))

    expect(
      await screen.findByRole('button', { name: 'Verify email' }),
    ).toBeInTheDocument()
    expect(screen.getByLabelText('Email')).toHaveValue('alex@example.com')
  })

  it('pre-fills the verification screen from a deep link and signs in on success', async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith('/auth/signup/verify')) return jsonResponse(PAIR)
      if (url.endsWith('/auth/me')) return jsonResponse(PRINCIPAL)
      throw new Error(`unexpected ${url}`)
    })
    const { user } = renderApp(
      '/verify-email?email=alex@example.com&code=123456',
      fetchImpl,
    )

    expect(screen.getByLabelText('Verification code')).toHaveValue('123456')
    await user.click(screen.getByRole('button', { name: 'Verify email' }))

    expect(await screen.findByRole('heading', { name: 'Account' })).toBeInTheDocument()
  })

  it('opens the forgot-password screen from the login link', async () => {
    const { user } = renderApp('/login', vi.fn())

    await user.click(screen.getByRole('button', { name: 'Forgot password?' }))

    expect(
      await screen.findByRole('button', { name: 'Send reset code' }),
    ).toBeInTheDocument()
  })

  it('requests a reset code then carries the email to the reset screen', async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith('/auth/password-reset/request')) {
        return jsonResponse(
          { detail: 'If an account exists, a code has been sent.' },
          202,
        )
      }
      throw new Error(`unexpected ${url}`)
    })
    const { user } = renderApp('/forgot-password', fetchImpl)

    await user.type(screen.getByLabelText('Email'), 'alex@example.com')
    await user.click(screen.getByRole('button', { name: 'Send reset code' }))

    await user.click(await screen.findByRole('button', { name: 'Enter reset code' }))

    expect(
      await screen.findByRole('button', { name: 'Reset password' }),
    ).toBeInTheDocument()
    expect(screen.getByLabelText('Email')).toHaveValue('alex@example.com')
  })

  it('pre-fills the reset screen from a deep link and signs in on success', async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith('/auth/password-reset/confirm')) return jsonResponse(PAIR)
      if (url.endsWith('/auth/me')) return jsonResponse(PRINCIPAL)
      throw new Error(`unexpected ${url}`)
    })
    const { user } = renderApp(
      '/reset-password?email=alex@example.com&code=418203',
      fetchImpl,
    )

    expect(screen.getByLabelText('Reset code')).toHaveValue('418203')
    await user.type(screen.getByLabelText('New password'), 'GoblinGuide!23x')
    await user.click(screen.getByRole('button', { name: 'Reset password' }))

    expect(await screen.findByRole('heading', { name: 'Account' })).toBeInTheDocument()
  })
})

describe('<App> — return_to back link', () => {
  const cookieRestore = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/api/v1/auth/refresh')) {
      expect(init?.credentials).toBe('include')
      return jsonResponse({ access_token: 'a', token_type: 'bearer' })
    }
    if (url.endsWith('/auth/me')) return jsonResponse(PRINCIPAL)
    throw new Error(`unexpected ${url}`)
  })

  it('offers a "Back to <label>" link on the account screen when return_to is set', async () => {
    renderApp(
      '/?return_to=https%3A%2F%2Ftamiyo.example.test%2F&return_label=Tamiyo%20Scroll',
      cookieRestore,
      true,
    )
    const back = await screen.findByRole('link', { name: '← Back to Tamiyo Scroll' })
    expect(back).toHaveAttribute('href', 'https://tamiyo.example.test/')
  })

  it('shows no back link without return_to', async () => {
    renderApp('/', cookieRestore, true)
    await screen.findByRole('heading', { name: 'Account' })
    expect(screen.queryByRole('link', { name: /^← Back to/ })).not.toBeInTheDocument()
  })

  it('ignores a non-http(s) return_to (no open redirect)', async () => {
    renderApp('/?return_to=javascript%3Aalert(1)&return_label=Evil', cookieRestore, true)
    await screen.findByRole('heading', { name: 'Account' })
    expect(screen.queryByRole('link', { name: /^← Back to/ })).not.toBeInTheDocument()
  })
})

describe('<App> — /sso handoff (ADR-21)', () => {
  const KARN = {
    key: 'karn_jupyter',
    name: 'Karn Tablets',
    description: 'ML.',
    url: 'https://karn.test',
    logo_svg: '<svg/>',
    access: 'role_denied',
    min_role: 'ml_developer',
  }
  const REDIRECT = 'https://karn.test/_gate/callback?code=c0de&state=st-1'

  function signedIn(authorize: (init?: RequestInit) => Response) {
    return vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith('/api/v1/auth/refresh')) {
        return jsonResponse({ access_token: 'a', token_type: 'bearer' })
      }
      if (url.endsWith('/auth/me')) return jsonResponse(PRINCIPAL)
      if (url.endsWith('/api/v1/applications')) return jsonResponse([KARN])
      if (url.endsWith('/api/v1/sso/authorize')) return authorize(init)
      throw new Error(`unexpected ${url}`)
    })
  }

  function authorizeCalls(fetchImpl: ReturnType<typeof vi.fn>) {
    return fetchImpl.mock.calls.filter(([url]) => String(url).endsWith('/sso/authorize'))
  }

  beforeEach(() => {
    vi.mocked(leaveTo).mockClear()
  })

  it('bounces a signed-out visit to the login screen, keeping app and state', async () => {
    renderApp('/sso?app=karn_jupyter&state=st-1', vi.fn())
    expect(
      await screen.findByRole('heading', { name: "Barrin's Identity" }),
    ).toBeInTheDocument()
    expect(window.location.pathname).toBe('/login')
    expect(decodeURIComponent(window.location.search)).toContain(
      'next=/sso?app=karn_jupyter&state=st-1',
    )
  })

  it('asks identity once and follows the returned redirect', async () => {
    const fetchImpl = signedIn((init) => {
      expect(JSON.parse(String(init?.body))).toEqual({
        application_key: 'karn_jupyter',
        state: 'st-1',
      })
      return jsonResponse({ redirect_url: REDIRECT })
    })
    renderApp('/sso?app=karn_jupyter&state=st-1', fetchImpl, true)

    await waitFor(() => expect(leaveTo).toHaveBeenCalledWith(REDIRECT))
    expect(authorizeCalls(fetchImpl)).toHaveLength(1)
  })

  it('shows the denial, named after the app, on a 403', async () => {
    renderApp(
      '/sso?app=karn_jupyter&state=st-1',
      signedIn(() => jsonResponse({ detail: 'no' }, 403)),
      true,
    )
    expect(
      await screen.findByRole('heading', {
        name: "Your account can't open Karn Tablets",
      }),
    ).toBeInTheDocument()
    expect(leaveTo).not.toHaveBeenCalled()
  })

  it('says the app is unavailable on a 404', async () => {
    renderApp(
      '/sso?app=unknown&state=st-1',
      signedIn(() => jsonResponse({ detail: 'no' }, 404)),
      true,
    )
    expect(
      await screen.findByRole('heading', { name: "This application isn't available" }),
    ).toBeInTheDocument()
  })

  it('offers a retry on any other error, which mints a new code', async () => {
    let calls = 0
    const fetchImpl = signedIn(() => {
      calls += 1
      return calls === 1
        ? jsonResponse({ detail: 'boom' }, 500)
        : jsonResponse({ redirect_url: REDIRECT })
    })
    const { user } = renderApp('/sso?app=karn_jupyter&state=st-1', fetchImpl, true)

    await user.click(await screen.findByRole('button', { name: 'Try again' }))

    await waitFor(() => expect(leaveTo).toHaveBeenCalledWith(REDIRECT))
    expect(authorizeCalls(fetchImpl)).toHaveLength(2)
  })

  it.each(['/sso?state=st-1', '/sso?app=karn_jupyter&state='])(
    'rejects an incomplete link without calling identity (%s)',
    async (path) => {
      const fetchImpl = signedIn(() => jsonResponse({ redirect_url: REDIRECT }))
      renderApp(path, fetchImpl, true)

      expect(
        await screen.findByRole('heading', { name: 'This sign-in link is incomplete' }),
      ).toBeInTheDocument()
      expect(authorizeCalls(fetchImpl)).toHaveLength(0)
    },
  )

  it('shows the incomplete-link notice when identity wants a state (422)', async () => {
    const fetchImpl = signedIn((init) => {
      expect(JSON.parse(String(init?.body))).toEqual({ application_key: 'karn_jupyter' })
      return jsonResponse({ detail: 'This application requires a state.' }, 422)
    })
    renderApp('/sso?app=karn_jupyter', fetchImpl, true)

    expect(
      await screen.findByRole('heading', { name: 'This sign-in link is incomplete' }),
    ).toBeInTheDocument()
    expect(leaveTo).not.toHaveBeenCalled()
  })

  it('passes next on for a session-mode app and follows the returned redirect', async () => {
    const fetchImpl = signedIn((init) => {
      expect(JSON.parse(String(init?.body))).toEqual({
        application_key: 'tamiyo_scroll',
        next: '/team/ABC?tab=decks',
      })
      return jsonResponse({ redirect_url: 'https://tamiyo.test/team/ABC?tab=decks' })
    })
    renderApp(
      `/sso?app=tamiyo_scroll&next=${encodeURIComponent('/team/ABC?tab=decks')}`,
      fetchImpl,
      true,
    )

    await waitFor(() =>
      expect(leaveTo).toHaveBeenCalledWith('https://tamiyo.test/team/ABC?tab=decks'),
    )
    expect(authorizeCalls(fetchImpl)).toHaveLength(1)
  })

  it('keeps next through the login bounce', async () => {
    const sso = `/sso?app=tamiyo_scroll&next=${encodeURIComponent('/tracker')}`
    renderApp(sso, vi.fn())
    expect(
      await screen.findByRole('heading', { name: "Barrin's Identity" }),
    ).toBeInTheDocument()
    expect(new URLSearchParams(window.location.search).get('next')).toBe(sso)
  })
})
