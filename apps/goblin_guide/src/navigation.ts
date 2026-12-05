/**
 * Full-page navigation away from Goblin Guide. Isolated in its own module so
 * tests can replace it (jsdom does not implement real navigation).
 */
export function leaveTo(url: string): void {
  window.location.assign(url)
}
