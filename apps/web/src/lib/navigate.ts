/** Full-page navigation to another origin (an OAuth client's verified redirect URI). Its own module so tests can
 * replace it. */
export function goTo(url: string): void {
  window.location.assign(url);
}
