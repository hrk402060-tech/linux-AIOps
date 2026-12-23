import assert from 'node:assert/strict';
import test from 'node:test';
import { checkPageReads } from './check-page-reads.mjs';

const imports = `
  import { getAssets as read, updateAsset } from '../api/assets';
  import { useResource as resource } from '../hooks/useResource';
`;
const check = (source, file = 'pages/Example.tsx') => checkPageReads(file, imports + source);

test('reports each unguarded read even when the same page already uses the store', () => {
  const findings = check(`
    resource(['assets'], read);
    useEffect(() => { void read().then(setAssets) }, []);
    useEffect(read, []);
    const refresh = () => read();
    setInterval(refresh, 5000);
    resource(['broken'], read());
  `);
  assert.equal(findings.length, 4);
  assert.match(findings[0], /pages\/Example.tsx:6:\d+.*getAssets/);
});

test('detects GET clients, namespace calls and aliases in custom hooks', () => {
  const findings = check(`
    import * as api from '../api/assets';
    import { apiFetch as request } from '../api/client';
    export function useExample() {
      request('/rows');
      window.fetch('/rows', { method: 'get' });
      globalThis.fetch('/other');
      fetch('/rows');
      return api.getAssets();
    }
  `, 'hooks/useExample.ts');
  assert.equal(findings.length, 5);
});

test('permits views, writes, resource loaders and wrappers without flagging unrelated methods', () => {
  assert.deepEqual(check(`
    import { useCallback } from 'react';
    import { useExample } from '../hooks/useExample';
    const save = () => updateAsset(id, payload);
    const submit = () => fetch('/rows', { method: 'POST', body });
    const load = useCallback(() => read(), []);
    resource(['rows'], load);
    resource(['enabled'], async () => (await read('enabled')).map(transform));
    function useRows() { return resource(['all'], read); }
    function local(read: () => string) { return read(); }
    const localClient = { fetch: () => local(() => 'ok') };
    localClient.fetch();
    export function View() {
      const { data } = useExample();
      return <button onClick={save}>{form.getFieldValue('name')}</button>;
    }
  `), []);
});

test('a loader reused outside the store is still a bypass', () => {
  assert.equal(check(`
    const load = () => read();
    resource(['assets'], load);
    useEffect(() => { void load() }, []);
  `).length, 1);
});

test('accepts the shared paged loader but still checks reads outside it', () => {
  const hook = `import {usePagedResource} from '../hooks/usePagedResource';`;
  assert.deepEqual(check(`${hook} usePagedResource(['rows'], (page, signal) => read(page, signal));`), []);
  assert.equal(check(`${hook} usePagedResource(['rows'], read());`).length, 1);
});

test('component reads are subject to the same rules including nested management panels', () => {
  assert.equal(check('read();', 'components/settings/NewPanel.tsx').length, 1);
  assert.equal(check(`resource(['assets'], read);`, 'components/settings/NewPanel.tsx').length, 0);
  assert.equal(check(`import {getIdentityOptions} from '../api/identitySources';
    getIdentityOptions(); getIdentityOptions();`, 'components/AccessGate.tsx').length, 1);
});

test('settings drafts manage conditional loaders, not conditions or eager reads', () => {
  const useDraft = `import {useSettingsDraft} from './useSettingsDraft';`;
  assert.deepEqual(check(`${useDraft} useSettingsDraft(['a'], mail ? read : () => read());`), []);
  assert.equal(check(`${useDraft} useSettingsDraft(['a'], read() ? read : read());`).length, 2);
});

test('existing one-off exceptions do not cover a new read or another page', () => {
  const call = `import { getAssetCleanupPreview } from '../api/assets'; getAssetCleanupPreview(id);`;
  assert.equal(check(call, 'pages/AssetsPage.tsx').length, 0);
  assert.equal(check(call + 'getAssetCleanupPreview(id);', 'pages/AssetsPage.tsx').length, 1);
  assert.equal(check(call).length, 1);
});
