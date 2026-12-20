import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { GOBLIN_GUIDE_URL } from '@/config'
import { leaveTo } from '@/lib/navigation'
import { GoblinGuidePathRedirect, SignInRedirect } from './GoblinGuideRedirect'

// jsdom can't really navigate away; the redirect target is asserted here.
vi.mock('@/lib/navigation', () => ({ leaveTo: vi.fn() }))

let identity = { isAuthenticated: false, isBootstrapping: false }

vi.mock('@barrins/goblin-guide', () => ({
  useIdentity: () => identity,
}))

function Where() {
  const location = useLocation()
  return (
    <div>
      at {location.pathname}
      {location.search}
    </div>
  )
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/login" element={<SignInRedirect />} />
        <Route path="/signup" element={<SignInRedirect />} />
        <Route path="/forgot-password" element={<SignInRedirect />} />
        <Route path="/verify-email" element={<GoblinGuidePathRedirect />} />
        <Route path="/reset-password" element={<GoblinGuidePathRedirect />} />
        <Route path="*" element={<Where />} />
      </Routes>
    </MemoryRouter>,
  )
}

function ssoUrl(next?: string): string {
  const url = new URL('/sso', GOBLIN_GUIDE_URL)
  url.searchParams.set('app', 'tamiyo_scroll')
  if (next !== undefined) url.searchParams.set('next', next)
  return url.toString()
}

beforeEach(() => {
  vi.mocked(leaveTo).mockClear()
  identity = { isAuthenticated: false, isBootstrapping: false }
})

describe('the Goblin Guide sign-in URL', () => {
  it('is Goblin Guide /sso for tamiyo_scroll, with next when given', () => {
    renderAt(`/login?next=${encodeURIComponent('/team/ABC?tab=decks')}`)
    const url = new URL(vi.mocked(leaveTo).mock.calls[0][0])
    expect(url.origin).toBe(new URL(GOBLIN_GUIDE_URL).origin)
    expect(url.pathname).toBe('/sso')
    expect(url.searchParams.get('app')).toBe('tamiyo_scroll')
    expect(url.searchParams.get('next')).toBe('/team/ABC?tab=decks')
  })
})

describe('SignInRedirect (/login, /signup, /forgot-password)', () => {
  it.each(['/login', '/signup', '/forgot-password'])(
    'sends a signed-out visitor of %s to Goblin Guide, silently',
    (path) => {
      renderAt(path)
      expect(leaveTo).toHaveBeenCalledExactlyOnceWith(ssoUrl())
      expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    },
  )

  it('passes a same-origin next on', () => {
    renderAt(`/login?next=${encodeURIComponent('/decklist?deck=1')}`)
    expect(leaveTo).toHaveBeenCalledWith(ssoUrl('/decklist?deck=1'))
  })

  it.each(['https://evil.test/', '//evil.test/', 'tracker'])(
    'drops a next that is not a same-origin path (%s)',
    (next) => {
      renderAt(`/login?next=${encodeURIComponent(next)}`)
      expect(leaveTo).toHaveBeenCalledWith(ssoUrl())
    },
  )

  it('waits for the session restore before deciding', () => {
    identity = { isAuthenticated: false, isBootstrapping: true }
    renderAt('/login')
    expect(leaveTo).not.toHaveBeenCalled()
    expect(screen.getByText('Restoring your session…')).toBeInTheDocument()
  })

  it('sends a signed-in visitor straight to next, without leaving', () => {
    identity = { isAuthenticated: true, isBootstrapping: false }
    renderAt(`/login?next=${encodeURIComponent('/sessions')}`)
    expect(leaveTo).not.toHaveBeenCalled()
    expect(screen.getByText('at /sessions')).toBeInTheDocument()
  })

  it('sends a signed-in visitor with no next to /', () => {
    identity = { isAuthenticated: true, isBootstrapping: false }
    renderAt('/login')
    expect(screen.getByText('at /')).toBeInTheDocument()
  })
})

describe('GoblinGuidePathRedirect (/verify-email, /reset-password)', () => {
  it.each(['/verify-email', '/reset-password'])(
    'forwards an e-mailed %s link to Goblin Guide with its query',
    (path) => {
      renderAt(`${path}?email=alex%40example.com&code=123456`)
      const target = new URL(GOBLIN_GUIDE_URL)
      target.pathname = path
      target.search = '?email=alex%40example.com&code=123456'
      expect(leaveTo).toHaveBeenCalledExactlyOnceWith(target.toString())
    },
  )

  it('forwards even when signed in', () => {
    identity = { isAuthenticated: true, isBootstrapping: false }
    renderAt('/reset-password?email=a%40b.c&code=1')
    expect(leaveTo).toHaveBeenCalledOnce()
  })
})
