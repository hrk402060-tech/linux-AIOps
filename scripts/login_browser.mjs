import { mkdir } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

/** @param {string} directory */
export async function startLoginBrowser(directory) {
  const output = process.env.VISUAL_OUTPUT || directory;
  await mkdir(output, { recursive: true });
  const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
  return { browser, output };
}

/**
 * Use the local build unless explicitly checking a read-only site. Block all writes.
 * @param {import('playwright').Page} page
 * @param {string} [site]
 */
export async function openLogin(page, site) {
  const url = new URL(site || 'http://login.test/');
  const dist = new URL('../frontend/dist/', import.meta.url);
  await page.route('**/*', (route) => {
    const request = route.request();
    const { pathname, origin } = new URL(request.url());
    if (request.method() !== 'GET' || origin !== url.origin) return route.abort();
    if (site) return route.continue();
    if (pathname === '/api/v1/auth/identity/options') return route.fulfill({
      json: { local_login_enabled: true, ldap_enabled: false, oidc_enabled: false },
    });
    if (pathname.startsWith('/api/')) return route.fulfill({ status: 401, json: {} });
    if (pathname !== '/' && !/^\/assets\/[\w.-]+$/.test(pathname)) return route.abort();
    return route.fulfill({ path: fileURLToPath(new URL(pathname === '/' ? 'index.html' : pathname.slice(1), dist)) });
  });
  await page.goto(url.href, { waitUntil: 'networkidle' });
  await page.locator('.pl-auth input[autocomplete=username]').waitFor();
}
