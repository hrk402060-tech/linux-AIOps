// Zabbix executes this text in its own JavaScript runtime, without browser APIs.
const script = String.raw`var p = JSON.parse(value);
function check(ok, field) {
    if (!ok) { throw 'Invalid Linux Ops parameter: ' + field; }
}
check(/^https:\/\/(?:[A-Za-z0-9.-]+|\[[A-Fa-f0-9:]+\])(?::[0-9]{1,5})?\/api\/v1\/alert-ingest\/[a-zA-Z0-9-]+$/.test(p.url), 'url');
check(/^[a-zA-Z0-9_-]{32,128}$/.test(p.secret), 'secret');
check(/^[0-9]{1,20}$/.test(p.event_id), 'event_id');
check(p.event_value === '0' || p.event_value === '1', 'event_value');
check(/^[0-5]$/.test(p.severity), 'severity');
check(/^[A-Za-z0-9.:_-]{1,253}$/.test(p.host), 'host');
check(typeof p.name === 'string' && p.name.trim() !== '' && p.name !== '{EVENT.NAME}', 'name');
var raw = JSON.stringify({
    eventid: p.event_id, name: p.name.slice(0, 200), host: p.host,
    severity: p.severity, source_status: p.event_value === '1' ? 'firing' : 'resolved'
});
var now = Date.now();
var ts = String(Math.floor(now / 1000));
var nonce = 'zbx-' + p.event_id + '-' + p.event_value + '-' + now + '-' + Math.random().toString(36).slice(2);
var sig = hmac('sha256', p.secret, ts + '.' + nonce + '.' + raw);
var req = new HttpRequest();
req.addHeader('Content-Type: application/json');
req.addHeader('X-Alert-Timestamp: ' + ts);
req.addHeader('X-Alert-Nonce: ' + nonce);
req.addHeader('X-Alert-Signature: sha256=' + sig);
var reply;
try { reply = req.post(p.url, raw); }
catch (err) { throw 'Linux Ops: connection failed'; }
var status = req.getStatus();
if (status !== 200 && status !== 201) { throw 'Linux Ops: HTTP ' + status; }
try { check(!!JSON.parse(reply).id, 'response'); }
catch (err) { throw 'Linux Ops: invalid receipt'; }
return 'OK';`;

export function zabbixMacro(id: string) {
  return `{$LINUX_OPS_${id.replace(/-/g, '').toUpperCase()}_SECRET}`;
}

export function zabbixMedia(id: string, origin: string) {
  const url = `${origin}/api/v1/alert-ingest/${id}`;
  const params = {
    url, secret: zabbixMacro(id), event_id: '{EVENT.ID}', event_value: '{EVENT.VALUE}',
    severity: '{EVENT.NSEVERITY}', host: '{HOST.IP}', name: '{EVENT.NAME}',
  };
  return {
    zabbix_export: {
      version: '7.0',
      media_types: [{
        name: `Linux Ops ${id}`, type: 'WEBHOOK',
        parameters: Object.entries(params).map(([name, value]) => ({ name, value })),
        script, timeout: '10s',
        message_templates: ['PROBLEM', 'RECOVERY'].map(operation_mode => ({
          event_source: 'TRIGGERS', operation_mode,
          subject: '{EVENT.NAME}', message: '{EVENT.ID} {HOST.IP} {EVENT.VALUE}',
        })),
      }],
    },
  };
}
