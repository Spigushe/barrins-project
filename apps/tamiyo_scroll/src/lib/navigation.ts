/**
 * Full-page navigation away from Tamiyo Scroll (to Goblin Guide). Isolated in
 * its own module so tests can replace it (jsdom does not implement real
 * navigation). `replace`, not `assign`: the redirecting route must not stay in
 * the history, or Back would bounce the user straight to Goblin Guide again.
 */
export function leaveTo(url: string): void {
  window.location.replace(url)
}
