import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
const dist = new URL('../frontend/dist/', import.meta.url);
const origin = 'http://workspace.test';
const admin = { id: 'admin', username: 'admin', role: 'admin', enabled: true, must_change_password: false };
const users = ['Alpha', 'Beta'].map(id => ({
  ...admin, id, username: id, role: 'operator', asset_scope: 'assigned', access_revision: 1,
}));
const rows = Array.from({ length: 28 }, (_, i) => ({
  id: `i-${i}`, title: `Incident ${i}`, description: 'test', asset_id: 'a', asset_name: 'Server',
  created_at: '2026-12-01T12:00:00Z', status: 'open', severity: 'medium',
}));

async function verify(browser, width) {
  const page = await browser.newPage({
    viewport: { width, height: 900 }, timezoneId: 'America/New_York', serviceWorkers: 'block',
  });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const go = name => page.goto(`${origin}/?page=${name}`);
  const button = name => page.getByRole('button', { name, exact: true });
  const delayed = new Map();
  let revoked = false;
  let readsAfterRevocation = 0;
  let nextPageAttempts = 0;
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const reply = (json, status = 200) => route.fulfill({ json, status });
    if (url.origin !== origin) return route.abort();
    if (path === '/' || /^\/assets\/[\w.-]+$/.test(path)) {
      return route.fulfill({ path: fileURLToPath(new URL(path === '/' ? 'index.html' : path.slice(1), dist)) });
    }
    if (revoked) {
      readsAfterRevocation++;
      return reply({}, 401);
    }
    if (path.endsWith('/auth/me')) return reply(admin);
    if (path.endsWith('/system/preferences')) return reply({
      platform_name: 'Offline', timezone: 'Asia/Shanghai', display_density: 'comfortable', default_page: 'incidents',
    });
    if (path.endsWith('/auth/users')) return reply(users);
    if (path === '/api/v1/assets') {
      const items = [{ id: 'a', name: 'Server', host: '192.0.2.1', labels: [], status: 'online',
        environment: 'production', os_family: 'ubuntu', lifecycle_status: 'enabled' }];
      return reply(url.searchParams.has('limit')
        ? { items, total: 1, metrics: { total: 1, online: 1, production: 1, unknown: 0 } }
        : items);
    }
    if (path.endsWith('/auth/me/mfa')) return reply({ enabled: false });
    if (path.endsWith('/auth/me/mfa/confirm')) {
      revoked = true;
      return reply({ enabled: true, recovery_codes: ['OFFLINE-ONLY'] });
    }
    if (path.endsWith('/mfa/setup') || path.endsWith('/asset-access')) {
      const user = path.split('/')[5];
      const mfa = path.endsWith('/mfa/setup');
      const response = mfa ? { secret: user, otpauth_uri: `otpauth://totp/${user}` }
        : { user_id: user, revision: 1, asset_scope: 'assigned',
          entries: user === 'Alpha' ? [{ asset_id: 'a', can_ssh: false }] : [] };
      if (user === 'Alpha') {
        delayed.set(mfa, () => reply(response));
        return;
      }
      return reply(response);
    }
    if (path.endsWith('/incidents')) {
      const offset = Number(url.searchParams.get('offset'));
      if (offset === 20 && ++nextPageAttempts === 1) return reply({ detail: 'offline-page' }, 503);
      return reply({ items: rows.slice(offset, offset + 20), total: rows.length });
    }
    if (path.endsWith('/clusters')) {
      if (url.searchParams.get('search') === 'SECOND') return reply({ detail: 'offline-search' }, 503);
      if (url.searchParams.get('limit') === '1') return reply({ items: [], total: 0 });
      return reply({ total: 1, items: [{ id: 'first', name: 'FIRST', lifecycle: 'active', status: 'unknown' }] });
    }
    if (route.request().method() !== 'GET') errors.push(`Unexpected write: ${path}`);
    return route.abort();
  });

  await go('user-authorization');
  for (const mfa of [true, false]) {
    const open = i => mfa ? button(`设置 ${users[i].username} MFA`).click() : button('资产授权').nth(i).click();
    const sent = page.waitForRequest(req => req.url().includes('/Alpha/'));
    await open(0);
    await sent;
    await page.locator('.ant-modal-close').click();
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    await open(1);
    const value = page.locator('.ant-modal code').first();
    const checkbox = page.getByLabel('Server查看权限');
    if (mfa) await value.waitFor({ state: 'attached' });
    else await checkbox.waitFor({ state: 'attached' });
    await delayed.get(mfa)();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.match(await page.locator('.ant-modal-title').innerText(), /Beta/);
    if (mfa) assert.equal(await value.textContent(), 'Beta');
    else assert.equal(await checkbox.isChecked(), false);
    await page.locator('.ant-modal-close').click();
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
  }
  console.log(width, 'late authorization & MFA responses isolated');
  await go('incidents');
  const table = page.locator('.incidents-page tr[data-row-key]');
  await page.locator('.ant-pagination-item-2').click();
  await page.getByText(/仍显示第 1 页/).waitFor();
  assert.equal(await table.count(), 20);
  assert.equal(await table.first().getAttribute('data-row-key'), 'i-0');
  await page.locator('.incidents-page .ant-alert').getByRole('button', { name: /重\s*试/ }).click();
  await page.locator('tr[data-row-key="i-20"]').waitFor();
  assert.equal(await table.count(), 8);
  assert.equal(nextPageAttempts, 2);
  console.log(width, 'page 2 failure retained 20 rows; retry received 8');
  await go('assets');
  if (width < 900) await button('打开导航').click();
  await page.getByRole('menuitem', { name: /Kubernetes 管理/ }).click();
  const search = page.getByLabel('搜索 Kubernetes 集群');
  await search.fill('FIRST');
  const searched = page.waitForResponse(response => response.url().includes('search=FIRST'));
  await search.press('Enter');
  await searched;
  await page.locator('tr[data-row-key="first"]').waitFor();
  await search.fill('SECOND');
  await search.press('Enter');
  await page.getByText('列表加载失败', { exact: true }).waitFor();
  assert.equal(await page.locator('.kubernetes-page tr[data-row-key]').count(), 0);
  assert.equal(await page.locator('.kubernetes-page .ant-pagination').count(), 0);
  console.log(width, 'failed cluster search cleared prior rows');
  await go('user-security');
  await button('启用 MFA').click();
  await page.locator('input[autocomplete="one-time-code"]').fill('123456');
  await button('确认启用').click();
  await page.getByText('OFFLINE-ONLY').waitFor();
  await page.evaluate(() => {
    window.dispatchEvent(new Event('focus'));
    window.dispatchEvent(new Event('sentinel:session-expired'));
  });
  assert.equal(await page.locator('.mfa-recovery-codes').innerText(), 'OFFLINE-ONLY');
  assert.equal(readsAfterRevocation, 0);
  assert.ok(!await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]).includes('OFFLINE-ONLY')));
  await button('保存恢复码并重新登录').click();
  await page.locator('.platform-login').waitFor();
  assert.equal(await page.locator('.mfa-recovery-codes').count(), 0);
  assert.deepEqual(errors, []);
  console.log(width, 'recovery codes in memory only, cleared on acknowledgment');
  await page.close();
}

const browser = await chromium.launch({ channel: 'chrome', headless: true });
try {
  const widths = process.argv.includes('--desktop-only') ? [1440] : [1440, 390];
  for (const width of widths) await verify(browser, width);
} finally {
  await browser.close();
}
