import { formatPlatformDateTime } from '../utils/platformPreferences';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Drawer, Empty, Form, Input, InputNumber, Modal, Select, Skeleton, Space, Table, Tag, Tooltip, message } from 'antd';
import { Clock3, History, Play, Plus, RefreshCw, Settings2 } from 'lucide-react';
import type { AuthUser } from '../api/auth';
import { canAccessPage, permissionScope } from '../utils/pageAccess';
import { getCmdbTree } from '../api/cmdb';
import { createProbe, getProbePolicy, getProbeResults, getProbes, runProbe, updateProbe, updateProbePolicy, type HttpProbe, type ProbeCreate, type ProbeResult } from '../api/probes';
import { probeListSummary, type ProbeRow, type ResultSummary } from '../api/probeList';
import { usePageState, useResource } from '../hooks/useResource';
import { usePagedResource } from '../hooks/usePagedResource';
import { ResourceFailure } from '../components/ResourceFailure';
import { ProbeScheduleEditor, ScheduleCell } from './ProbeSchedule';
import { ProbeTargets, EndpointResults } from './ProbeTargets';

type HistoryTarget = Pick<HttpProbe, 'id' | 'name'>;

const errorLabels: Record<string, string> = { timeout: '超时', tls_error: 'TLS 校验失败', connection_error: '连接失败',
  dns_unavailable: '域名解析失败或超时', http_status_mismatch: 'HTTP 状态不符合预期',
  endpoint_failed: '有地址未通过', capacity: '拨测繁忙' };
const currentLabels = {
  healthy: { text: '通过', color: 'green' }, failed: { text: '失败', color: 'red' },
  stale: { text: '已过期', color: 'gold' }, disabled: { text: '已停用' },
  unobserved: { text: '未检查' }, unknown: { text: '状态未知' },
} satisfies Record<HttpProbe['current_status'], { text: string; color?: string }>;
const recheckLabels: Record<string, string> = {
  config_changed: '配置已变更', context_changed: '关联已变更', api_changed: '关联 API 已变更',
  invalid_result: '结果不可用',
};
function currentTag(probe: ProbeRow) {
  const { text, color } = currentLabels[probe.current_status] as { text: string; color?: string };
  const changed = probe.current_status === 'unobserved' && probe.current_reason_code
    ? recheckLabels[probe.current_reason_code] : undefined;
  return <Tag color={changed ? 'gold' : color}>{changed ?? text}</Tag>;
}
function historicalResult(result: ResultSummary | null) {
  if (!result) return '—';
  const outcome = result.status === 'healthy' ? '上次通过' : '上次失败';
  const detail = [
    result.http_status,
    result.latency_ms === null ? null : `${result.latency_ms} ms`,
    result.error_code ? errorLabels[result.error_code] : null,
  ].filter((value) => value !== null && value !== undefined);
  return <div><span>{outcome}</span>{detail.length ? <div>{detail.join(' · ')}</div> : null}</div>;
}
function resultTag(result: ProbeResult | null) {
  return result ? <Tag color={result.status === 'healthy' ? 'green' : 'red'}>{result.status === 'healthy' ? '通过' : errorLabels[result.error_code ?? ''] ?? '失败'}</Tag> : <Tag>未检查</Tag>;
}
function time(value: string) { return value ? formatPlatformDateTime(value, { hour12: false }) : '-'; }

function ProbeHistory({ target, scope }: { target: HistoryTarget; scope: string }) {
  const history = usePagedResource(['probes', 'history', scope, target.id],
    (page, signal) => getProbeResults(target.id, page, signal));
  const error = history.error && new Error(navigator.onLine
    ? `第 ${history.requestedPage} 页暂不可用` : '当前网络离线，连接恢复后将自动重试');
  return <>
    <p>{target.name}</p>
    <ResourceFailure title="检查历史" {...history} error={error} retained={!!history.data} />
    {history.loading && <Skeleton active aria-label="正在读取检查历史" />}
    {history.refreshing && <div role="status">正在读取第 {history.requestedPage} 页</div>}
    {history.data && <Table<ProbeResult> rowKey="id" dataSource={history.data.items} scroll={{ x: 850 }}
      locale={{ emptyText: '暂无检查历史' }}
      pagination={{ current: history.page, pageSize: 10, total: history.data.total, showSizeChanger: false, onChange: history.setPage }}
      columns={[
        { title: '时间', dataIndex: 'checked_at', render: time, width: 180 }, { title: '结论', render: (_, item) => resultTag(item), width: 120 },
        { title: '实际 / 预期', render: (_, item) => `${item.http_status ?? '-'} / ${item.expected_status}`, width: 120 },
        { title: '耗时', dataIndex: 'latency_ms', render: (value: number | null) => value === null ? '—' : `${value}ms`, width: 90 },
        { title: '操作人', width: 120, render: (_, item) => <div>{item.operator_username}
          {item.config_snapshot?.trigger === 'schedule' && <div><Tag>定时</Tag></div>}</div> },
        { title: '证据', render: (_, item) => <div style={{ overflowWrap: 'anywhere' }}>{item.method} {item.url}
          {item.config_snapshot?.endpoints ? <EndpointResults items={item.config_snapshot.endpoints} />
            : item.config_snapshot?.address && <div>资产 IP：{item.config_snapshot.address}</div>}
          <div>trace: {item.trace_id}</div><div>service: {item.service_id} · asset: {item.asset_id}</div></div>, width: 260 },
      ]} />}
  </>;
}

export function ProbesPage({ currentUser, initialServiceId, initialProbe, onBackToService }: {
  currentUser: AuthUser; initialServiceId?: string; initialProbe?: { id: string; name: string }; onBackToService?: () => void;
}) {
  const readOnly = !canAccessPage(currentUser, 'probes', 'write');
  const isAdmin = currentUser.role === 'admin';
  const [page, setPage] = usePageState(initialServiceId || initialProbe ? null : 'probes:page', 1);
  const [filter, setFilter] = usePageState<string | undefined>(initialServiceId || initialProbe ? null : 'probes:filter', initialServiceId);
  const catalog = useResource(['cmdb', 'active'], () => getCmdbTree(), { enabled: canAccessPage(currentUser, 'cmdb') });
  const services = useMemo(() => catalog.data?.businesses.flatMap(business => business.applications
    .filter(app => app.lifecycle_status === 'active').flatMap(app => app.services.filter(item => item.lifecycle_status === 'active'))) ?? [],
    [catalog.data]);
  const list = useResource(['probes', 'list', filter ?? null, page],
    signal => getProbes(filter, page, signal).then(probeListSummary),
    { staleMs: 10_000, pollMs: 30_000, maxAgeMs: 60_000 });
  const [cidrs, setCidrs] = useState<string[]>([]);
  const [policyOpen, setPolicyOpen] = useState(false);
  const [policyText, setPolicyText] = useState('');
  const [policySaving, setPolicySaving] = useState(false);
  const [policyLoading, setPolicyLoading] = useState(true);
  const [policyReady, setPolicyReady] = useState(false);
  const [policyError, setPolicyError] = useState('');
  const policyRequest = useRef(0);
  const [busy, setBusy] = useState<string>();
  const [editor, setEditor] = useState<{ row: ProbeRow; scope: string }>();
  const [error, setError] = useState('');
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const scope = JSON.stringify([currentUser.id, currentUser.role, currentUser.asset_scope,
    currentUser.access_revision, permissionScope(currentUser)]);
  const [selection, setSelection] = useState<{ target: HistoryTarget; scope: string } | undefined>(
    () => initialProbe ? { target: initialProbe, scope } : undefined);
  const denied = !!list.error && 'status' in list.error && [401, 403].includes(Number(list.error.status));
  const historyTarget = !denied && canAccessPage(currentUser, 'probes') && selection?.scope === scope
    ? selection.target : undefined;
  const [form] = Form.useForm<ProbeCreate>();
  const [messageApi, contextHolder] = message.useMessage();
  const serviceId = Form.useWatch('service_id', form);
  const assetId = Form.useWatch('asset_id', form);
  const targets = Form.useWatch('targets', form);
  const service = services.find((item) => item.id === serviceId);
  useEffect(() => {
    setOpen(false);
    form.resetFields();
  }, [form, scope]);
  const fail = (value: unknown) => setError(value instanceof Error ? value.message : '拨测请求失败');
  const loadPolicy = async () => {
    const request = ++policyRequest.current;
    setPolicyLoading(true); setPolicyReady(false); setPolicyError(''); setPolicyOpen(false); setPolicySaving(false);
    try {
      const policy = await getProbePolicy();
      if (request !== policyRequest.current) return;
      setCidrs(policy.allowed_cidrs);
      setPolicyText(policy.allowed_cidrs.join('\n')); setPolicyReady(true);
    } catch (value) {
      if (request === policyRequest.current) setPolicyError(value instanceof Error ? value.message : '批准网段读取失败');
    } finally { if (request === policyRequest.current) setPolicyLoading(false); }
  };
  useEffect(() => {
    if (!readOnly) void loadPolicy();
    return () => { ++policyRequest.current; };
  }, [currentUser.id, currentUser.role, readOnly]);
  useEffect(() => {
    if (selection && selection.scope !== scope) setSelection(undefined);
    if (editor && (denied || readOnly || !isAdmin || editor.scope !== scope)) setEditor(undefined);
    if (!denied) return;
    setSelection(undefined); setOpen(false); setPolicyOpen(false);
  }, [denied, scope, selection, editor, readOnly, isAdmin]);
  const canProbe = policyReady && !policyLoading && cidrs.length > 0;
  const savePolicy = async () => {
    if (!isAdmin || !policyReady || policyLoading || policySaving) return;
    const request = policyRequest.current;
    setPolicySaving(true);
    try {
      const policy = await updateProbePolicy(policyText);
      if (request !== policyRequest.current) return;
      setCidrs(policy.allowed_cidrs);
      setPolicyText(policy.allowed_cidrs.join('\n'));
      setPolicyOpen(false);
      messageApi.success(policy.allowed_cidrs.length ? '批准网段已保存' : '批准网段已清空，拨测将暂停');
    } catch (value) { if (request === policyRequest.current) fail(value); }
    finally { if (request === policyRequest.current) setPolicySaving(false); }
  };
  const run = async (target: ProbeRow) => {
    if (readOnly || !canProbe) return;
    setBusy(target.id); setError('');
    try { await runProbe(target.id); } catch (value) { fail(value); } finally { setBusy(undefined); }
  };
  const toggle = async (target: ProbeRow) => {
    setBusy(target.id); setError('');
    try { await updateProbe(target.id, !target.enabled); } catch (value) { fail(value); } finally { setBusy(undefined); }
  };
  const readHistory = ({ id, name }: HistoryTarget) => setSelection({ target: { id, name }, scope });
  const save = async (payload: ProbeCreate) => {
    if (readOnly || !canProbe) return;
    setSaving(true); setError('');
    try { await createProbe({ ...payload, api_id: payload.api_id ?? null }); setOpen(false); form.resetFields(); }
    catch (value) { fail(value); } finally { setSaving(false); }
  };
  return <section className="probes-page">{contextHolder}{error && <Alert type="error" showIcon message={error} closable onClose={() => setError('')} />}
    <div className="page-heading"><div><h1>API 拨测</h1><p className="page-subtitle">对业务端点执行只读连通性检查，记录每次执行结果与证据。</p></div><Space>{isAdmin && policyReady ? <Button size="small" icon={<Settings2 size={15} />} onClick={() => setPolicyOpen(true)}>批准网段</Button> : null}<Tooltip title="刷新"><Button aria-label="刷新拨测" icon={<RefreshCw size={16} />} loading={list.loading || list.refreshing} onClick={() => void list.refresh()} /></Tooltip><Button icon={<Plus size={16} />} disabled={readOnly || !canProbe} onClick={() => { form.resetFields(); setOpen(true); }}>新增目标</Button></Space></div>
    {onBackToService ? <Button type="link" onClick={onBackToService}>返回原服务</Button> : null}
    {policyError ? <Alert type="error" showIcon message="批准网段读取失败" description={<>{policyError}<Button type="link" aria-label="重试读取批准网段" onClick={() => void loadPolicy()}>重试</Button></>} /> : null}
    <Space style={{ margin: '16px 0' }}><Select aria-label="筛选服务" style={{ width: 240 }} allowClear placeholder="全部服务" value={filter} onChange={(value) => { setFilter(value); setPage(1); }} options={services.map((item) => ({ value: item.id, label: `${item.name} · ${item.code}` }))} /></Space>
    <ResourceFailure title="服务目录" {...catalog} retained={!!catalog.data} />
    <ResourceFailure title="拨测目标" {...list} error={denied ? new Error('无权查看拨测数据') : list.error} retained={!!list.data} />
    {list.loading && <Skeleton active aria-label="正在读取拨测目标" />}
    {list.data ? <div className="table-frame probes-table-frame"><Table<ProbeRow> rowKey="id" dataSource={list.data.items} scroll={{ x: 1450 }} locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无拨测目标" /> }} pagination={{ current: page, pageSize: 10, total: list.data.total, showSizeChanger: false, onChange: setPage }} columns={[
      { title: '目标 / 服务', width: 200, render: (_, item: ProbeRow) => <div><strong>{item.name}</strong>
        <div>{item.service_name} · {item.asset_name}</div>
        {item.targets && <Tag>{item.targets.kind === 'vip' ? '负载均衡 VIP' : '多服务器域名'} · {item.targets.count} 个地址</Tag>}
      </div> },
      { title: '地址', dataIndex: 'url', width: 300, render: (value: string) => <span style={{ overflowWrap: 'anywhere' }}>{value}</span> },
      { title: '规则', width: 110, render: (_, item) => `${item.method} → ${item.expected_status}` },
      { title: '当前状态', width: 130, render: (_, item) => currentTag(item) },
      { title: '最近一次执行结果', width: 160, render: (_, item) => historicalResult(item.latest_result) },
      { title: '执行时间', width: 170, render: (_, item) => item.latest_result ? time(item.latest_result.checked_at) : '—' },
      { title: '检查计划', width: 190, render: (_, item) => <ScheduleCell plan={item.schedule} /> },
      { title: '操作', width: 210, render: (_, item) => <Space>
        <Tooltip title="人工检查"><Button aria-label={`检查 ${item.name}`} icon={<Play size={15} />} loading={busy === item.id} disabled={readOnly || !canProbe || !item.enabled || Boolean(busy) || (!!item.targets && !isAdmin)} onClick={() => void run(item)} /></Tooltip>
        <Tooltip title="检查历史"><Button aria-label={`历史 ${item.name}`} icon={<History size={15} />} onClick={() => void readHistory(item)} /></Tooltip>
        {isAdmin && !readOnly && !denied && <Tooltip title="定时拨测"><Button aria-label={`定时 ${item.name}`}
          disabled={Boolean(busy) || !item.enabled} icon={<Clock3 size={15} />} onClick={() => setEditor({ row: item, scope })} /></Tooltip>}
        <Button size="small" disabled={readOnly || Boolean(busy) || (!!item.targets && !isAdmin)} onClick={() => void toggle(item)}>{item.enabled ? '停用' : '启用'}</Button>
      </Space> },
    ]} /></div> : null}
    <Modal title="新增拨测目标" open={open} onCancel={() => setOpen(false)} footer={null} destroyOnHidden>
      <Form form={form} layout="vertical" initialValues={{ method: 'HEAD', expected_status: 200, timeout_seconds: 5 }}
        onValuesChange={(changed: Partial<ProbeCreate>) => {
          if (changed.service_id || changed.asset_id) form.setFieldValue('targets', undefined);
          else if (!('targets' in changed) && targets?.kind === 'vip' && targets.approved) {
            form.setFieldValue('targets', { ...targets, approved: false });
          }
        }}
        onFinish={(payload) => void save(payload)}>
        <Form.Item name="name" label="目标名称" rules={[{ required: true, whitespace: true }]}><Input maxLength={120} /></Form.Item>
        <Form.Item name="service_id" label="目录服务" rules={[{ required: true }]}><Select options={services.map((item) => ({ value: item.id, label: `${item.name} · ${item.code}` }))} onChange={() => form.setFieldsValue({ asset_id: undefined, api_id: null })} /></Form.Item>
        <Form.Item name="asset_id" label="承载服务器" rules={[{ required: true }]}><Select options={(service?.assets ?? []).filter((item) => item.status === 'active').map((item) => ({ value: item.asset_id, label: `${item.asset_name} · ${item.asset_host}` }))} /></Form.Item>
        <Form.Item name="api_id" label="关联 API" rules={[{ required: !!targets, message: '请关联已登记的健康 API' }]}><Select allowClear options={(service?.apis ?? []).filter((item) => item.lifecycle_status === 'active' && ['GET', 'HEAD'].includes(item.http_method)).map((item) => ({ value: item.id, label: `${item.name} · ${item.http_method} ${item.path}` }))} onChange={(value) => { const api = service?.apis.find((item) => item.id === value); if (api) form.setFieldValue('method', api.http_method); }} /></Form.Item>
        <Form.Item name="url" label="完整 URL（IP 或业务域名）" rules={[{ required: true }]}><Input placeholder="https://orders.example.org/health" maxLength={1000} /></Form.Item>
        {isAdmin && <ProbeTargets primary={assetId} assets={service?.assets ?? []} />}
        <Form.Item name="method" label="方法"><Select options={[{ value: 'HEAD' }, { value: 'GET' }]} /></Form.Item>
        <Space><Form.Item name="expected_status" label="预期 HTTP 状态" rules={[{ required: true }]}><InputNumber min={200} max={599} /></Form.Item><Form.Item name="timeout_seconds" label="超时（秒）" rules={[{ required: true }]}><InputNumber min={1} max={5} /></Form.Item></Space>
        <Button htmlType="submit" type="primary" loading={saving} disabled={readOnly || !canProbe}>保存目标</Button>
      </Form>
    </Modal>
    <Modal title="拨测批准网段" open={isAdmin && policyOpen && policyReady} onCancel={() => setPolicyOpen(false)} onOk={() => void savePolicy()} okText="保存配置" cancelText="取消" confirmLoading={policySaving} okButtonProps={{ disabled: !isAdmin || !policyReady || policyLoading }} destroyOnHidden>
      <Input.TextArea aria-label="批准网段" value={policyText} onChange={(event) => setPolicyText(event.target.value.replace(/,/g, '\n'))} rows={5} placeholder="192.0.2.0/24&#10;198.51.100.10/32" />
    </Modal>
    {editor && editor.scope === scope && isAdmin && !readOnly && !denied &&
      <ProbeScheduleEditor row={editor.row} canEnable={canProbe && editor.row.enabled}
        close={() => setEditor(active => active === editor ? undefined : active)} />}
    <Drawer title="检查历史" open={Boolean(historyTarget)} width={800} onClose={() => setSelection(undefined)} destroyOnHidden>
      {historyTarget && <ProbeHistory target={historyTarget} scope={scope} />}
    </Drawer>
  </section>;
}
