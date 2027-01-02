import { describe, expect, it, vi } from 'vitest';
import { zabbixMedia } from './zabbixMedia';

const connectorId = '45b88fd8-57db-48a9-9514-19e22567a3fa';
const target = `https://ops.example.org/api/v1/alert-ingest/${connectorId}`;
const media = () => zabbixMedia(connectorId, 'https://ops.example.org').zabbix_export.media_types[0];

function dispatch(values: Record<string, string | undefined>, status = 201) {
  const post = vi.fn(() => JSON.stringify({ id: 'example', status: 'open' }));
  const headers: string[] = [];
  const signer = vi.fn(() => 'a'.repeat(64));
  const event = {
    url: target, secret: 's'.repeat(43), event_id: '9876543210987654321', event_value: '1',
    host: '192.0.2.1', name: '磁盘空间过低', severity: '4', ...values,
  };
  class Request {
    addHeader(header: string) { headers.push(header); }
    post = post;
    getStatus() { return status; }
  }
  const execute = new Function('value', 'HttpRequest', 'hmac', media().script);
  return { post, headers, signer, send: () => execute(JSON.stringify(event), Request, signer) };
}

describe('Zabbix 7.0 媒介', () => {
  it('模板中接收地址固定到连接器，未配置真实密钥，保留事件编号宏', () => {
    const fields = Object.fromEntries(media().parameters.map(p => [p.name, p.value]));
    expect(fields).toMatchObject({ event_id: '{EVENT.ID}', event_value: '{EVENT.VALUE}', url: target });
    expect(fields.secret).toMatch(/^\{\$[A-Z0-9_]+\}$/);
    expect(media().message_templates.map(t => t.operation_mode)).toEqual(['PROBLEM', 'RECOVERY']);
  });

  it.each([['1', 'firing', 201], ['0', 'resolved', 200]] as const)('发送 %s 的签名覆盖发送的原文', (value, state, code) => {
    const e = dispatch({ event_value: value }, code);
    e.send();
    expect(e.post).toHaveBeenCalledWith(target, expect.any(String));
    const raw = String(e.post.mock.calls[0].at(1));
    expect(JSON.parse(raw)).toMatchObject({ eventid: '9876543210987654321', source_status: state, name: '磁盘空间过低' });
    const header = (n: string) => e.headers.find(h => h.startsWith(n + ': '))?.slice(n.length + 2);
    const nonce = header('X-Alert-Nonce');
    expect(nonce).toMatch(/^[A-Za-z0-9._~-]{16,128}$/);
    expect(e.signer).toHaveBeenCalledWith('sha256', 's'.repeat(43), `${header('X-Alert-Timestamp')}.${nonce}.${raw}`);
    expect(header('X-Alert-Signature')).toEqual('sha256=' + 'a'.repeat(64));
    expect(raw).not.toContain('s'.repeat(43));
  });

  it.each([{ secret: '{$UNSET}' }, { event_value: 'update' }, { event_id: '{EVENT.ID}' },
    { host: '{HOST.IP}' }, { url: 'http://ops.example.org/api/v1/alert-ingest/1' }])('拒绝错误参数 %o', values => {
    const e = dispatch(values);
    expect(e.send).toThrow();
    expect(e.post).not.toHaveBeenCalled();
  });

  it('上游拒绝时返回脱敏失败而非成功', () => {
    const e = dispatch({}, 401);
    expect(e.send).toThrow(/401/);
  });
});
