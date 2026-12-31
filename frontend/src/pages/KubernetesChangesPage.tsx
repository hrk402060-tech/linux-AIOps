import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Form, Input, InputNumber, Select, Skeleton, Tag, Tooltip } from 'antd';
import { ClipboardList, ListChecks, RefreshCw } from 'lucide-react';
import { kubernetesRequestError } from '../api/kubernetes';
import {
  checkKubernetesChange, getHelmCharts, getKubernetesChangeCapabilities, previewHelmChange,
  type ChangeParameters, type ChangePreflight,
} from '../api/kubernetesChanges';
import { ResourceFailure } from '../components/ResourceFailure';
import { useResource } from '../hooks/useResource';
import { formatPlatformDateTime } from '../utils/platformPreferences';
import { HelmResources, KubernetesHelmApprovals } from './KubernetesHelmApprovals';
import { KubernetesBackupRegistry } from './KubernetesBackupRegistry';
import { ChangeTargetPicker, useChangeTarget, type ChangeLink, type Target } from './KubernetesChangesPageTarget';
import './kubernetesChanges.css';

type Action = ChangeParameters['action'];
type ChangeFields = { additional_nodes?: number; target_version?: string; namespace?: string;
  backup_name?: string; release_name?: string; chart_id?: string; chart_digest?: string };

const actions: Array<{ value: Action; label: string }> = [
  { value: 'scale', label: '节点扩容' }, { value: 'upgrade', label: '版本升级' },
  { value: 'backup', label: '备份预检' }, { value: 'restore', label: '恢复预检' },
  { value: 'helm', label: 'Helm 预检' },
];
const scope: Record<Action, string> = {
  scale: '这里只做扩容预检。实际变更需在变更工单中选择受信方案并完成审批。',
  upgrade: '这里只做版本预检。实际升级需在变更工单中选择受信方案并完成审批。',
  backup: '这里可登记已有备份、校验文件及预检。生成备份需在变更工单中申请受信方案。',
  restore: '这里可校验文件、登记候选目标及预检。执行恢复需在变更工单中申请受信方案。',
  helm: 'Helm 预检不部署应用。安装、升级与回退须申请受信方案。回退可跨多个修订，目标仅限已核验的历史版本。请在变更工单中核对目标修订、工单编号和来源摘要。',
};
const labelPattern = /^[a-z0-9]([a-z0-9-]*[a-z0-9])?$/;
const statuses = {
  passed: { label: '通过', color: 'success' }, blocked: { label: '阻断', color: 'error' },
  unverified: { label: '待验证', color: 'warning' },
};

function parameters(action: Action, fields: ChangeFields): ChangeParameters {
  const namespace = fields.namespace?.trim() ?? '';
  switch (action) {
    case 'scale': return { action, additional_nodes: fields.additional_nodes ?? 0 };
    case 'upgrade': return { action, target_version: fields.target_version?.trim() ?? '' };
    case 'backup': return { action, namespace };
    case 'restore': return { action, namespace, backup_name: fields.backup_name?.trim() ?? '' };
    case 'helm': return { action, namespace, release_name: fields.release_name?.trim() ?? '',
      chart_id: fields.chart_id?.trim() ?? '', chart_digest: fields.chart_digest?.trim() ?? '' };
  }
}

function TextField({ name, label, maxLength, pattern }: {
  name: keyof ChangeFields; label: string; maxLength: number; pattern: RegExp;
}) {
  return <Form.Item name={name} label={label} rules={[
    { required: true, message: `请输入${label}` }, { pattern, message: `${label}格式无效` },
  ]}><Input maxLength={maxLength} autoComplete="off" /></Form.Item>;
}

function ChangeInputs({ action }: { action: Action }) {
  if (action === 'scale') return <Form.Item name="additional_nodes" label="新增节点数" rules={[
    { required: true, type: 'integer', min: 1, max: 100, message: '请输入 1 到 100 之间的整数' },
  ]}><InputNumber min={1} max={100} precision={0} /></Form.Item>;
  if (action === 'upgrade') return <TextField name="target_version" label="目标版本" maxLength={13}
    pattern={/^v?[1-9]\d?\.(0|[1-9]\d{0,2})\.(0|[1-9]\d{0,3})$/} />;
  return <>
    <TextField name="namespace" label={action === 'restore' ? '恢复目标命名空间' : '命名空间'}
      maxLength={63} pattern={labelPattern} />
    {action === 'restore' && <TextField name="backup_name" label="备份名称" maxLength={63} pattern={labelPattern} />}
    {action === 'helm' && <>
      <TextField name="release_name" label="发布名称" maxLength={53} pattern={labelPattern} />
    </>}
  </>;
}

function PreflightResult({ result }: { result: ChangePreflight }) {
  const blocked = result.status === 'blocked';
  return <section className="k8s-preflight-result" aria-label="预检结果" aria-live="polite">
    <Alert type={blocked ? 'error' : 'warning'} showIcon
      message={blocked ? '预检受阻 · 未执行' : '基础预检通过 · 待验证 · 未执行'} />
    <dl>
      <div><dt>登记版本</dt><dd>{result.current_version ?? '未知'}</dd></div>
      <div><dt>就绪节点</dt><dd>{result.node_count === null || result.ready_nodes === null
        ? '未知' : `${result.ready_nodes} / ${result.node_count}`}</dd></div>
      <div><dt>快照时间</dt><dd>{result.observed_at ? formatPlatformDateTime(result.observed_at) : '无有效快照'}</dd></div>
      <div><dt>审计编号</dt><dd>{result.trace_id}</dd></div>
    </dl>
    <ul>{result.checks.map((check) => <li key={check.code}>
      <Tag color={statuses[check.status].color}>{statuses[check.status].label}</Tag><span>{check.label}</span>
    </li>)}</ul>
  </section>;
}

export function KubernetesChangesPage({ initialCluster, initialAction, onOperations }: {
  initialCluster?: Target; initialAction?: Action; onOperations?: ChangeLink;
}) {
  const [form] = Form.useForm<ChangeFields>();
  const [reload, setReload] = useState(0);
  const target = useChangeTarget(initialCluster);
  const { cluster, list, unavailable } = target;
  const [action, setAction] = useState<Action>(initialAction ?? 'scale');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<ChangePreflight>();
  const [helmPreview, setHelmPreview] = useState<Awaited<ReturnType<typeof previewHelmChange>>>();
  const requestRef = useRef<AbortController>();
  const capability = useResource(['kubernetes', 'change-capabilities', cluster?.id, cluster?.revision],
    async signal => {
      if (!cluster) throw new Error('请选择目标集群');
      const value = await getKubernetesChangeCapabilities(cluster.id, signal);
      if (value.cluster_id !== cluster.id || value.cluster_revision !== cluster.revision) {
        throw new Error('集群或修订已变化，请刷新集群后重试');
      }
      return value;
    }, { enabled: !!cluster, volatile: true, staleMs: 0, maxAgeMs: 30_000 });
  const catalog = useResource(['kubernetes', 'preflight-charts', cluster?.id, cluster?.revision], getHelmCharts,
    { enabled: action === 'helm' && !!cluster, staleMs: 0, maxAgeMs: 30_000, volatile: true });
  const capabilities = capability.data;
  const helmCharts = catalog.data?.charts ?? [];
  const helmEnabled = !!catalog.data?.enabled && !catalog.error && !catalog.refreshing;

  function clearResult() { setResult(undefined); setHelmPreview(undefined); setError(''); }

  useEffect(() => {
    clearResult();
    setBusy(false);
    return () => { requestRef.current?.abort(); requestRef.current = undefined; };
  }, [cluster?.id, cluster?.revision]);

  async function run(fields: ChangeFields) {
    if (!cluster || requestRef.current || unavailable || (action === 'helm' && !helmEnabled)) return;
    const controller = new AbortController();
    requestRef.current = controller;
    clearResult();
    setBusy(true);
    try {
      if (action === 'helm') {
        const value = await previewHelmChange(cluster.id, cluster.revision,
          { chart_id: fields.chart_id?.trim() ?? '', chart_digest: helmCharts.find((chart) => chart.id === fields.chart_id)?.digest ?? '',
            namespace: fields.namespace?.trim() ?? '', release_name: fields.release_name?.trim() ?? '' }, controller.signal);
        if (!controller.signal.aborted) { setHelmPreview(value); setResult(value.preflight); }
      } else {
        const value = await checkKubernetesChange(cluster.id, cluster.revision, parameters(action, fields), controller.signal);
        if (!controller.signal.aborted) setResult(value);
      }
    } catch (reason) {
      if (!controller.signal.aborted) setError(kubernetesRequestError(reason));
    } finally {
      if (requestRef.current === controller) requestRef.current = undefined;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <section className="k8s-preflight">
    <div className="page-heading"><h2>集群变更预检</h2><Tooltip title="刷新集群">
      <Button aria-label="刷新集群" disabled={busy} loading={list.loading || list.refreshing} icon={<RefreshCw size={16} />}
        onClick={() => {
          clearResult(); setReload(value => value + 1);
          void list.refresh(); void capability.refresh(); void catalog.refresh();
        }} />
    </Tooltip></div>
    <ChangeTargetPicker target={target} busy={busy} onChange={() => { clearResult(); form.resetFields(); }}>
      <Select aria-label="变更类型" value={action} options={actions} disabled={busy}
        onChange={(value) => { clearResult(); form.resetFields(); setAction(value); }} />
      {onOperations && <Button icon={<ClipboardList size={15} />} disabled={!cluster || busy || unavailable}
        onClick={() => cluster && onOperations(cluster, action)}>前往变更工单</Button>}
    </ChangeTargetPicker>
    <Alert type="info" showIcon message={scope[action]} />
    <ResourceFailure title="预检能力" {...capability} retained={!!capabilities} />
    {capability.loading && <Skeleton active paragraph={{ rows: 1 }} title={false} />}
    <ResourceFailure title="受信 Chart" {...catalog} retained={!!catalog.data} />
    {capabilities && <section className="k8s-change-capabilities" aria-label="变更能力">
      <div className="k8s-change-capabilities-heading">
        <strong>预检能力</strong>
        <span>{capabilities.snapshot_freshness === 'fresh' ? '快照有效' : '快照不可用或已过期'}</span>
      </div>
      <div className="k8s-change-capability-list">
        {capabilities.actions.map((item) => <div key={item.action} className="k8s-change-capability">
          <Tag color={item.status === 'preview_only' ? 'warning' : 'error'}>
            {item.status === 'preview_only' ? '仅预检' : '不可用'}
          </Tag>
          <span>{actions.find(({ value }) => value === item.action)?.label ?? item.label}</span>
          <small>{item.reason}</small>
        </div>)}
      </div>
    </section>}
    <Form form={form} layout="vertical" preserve={false} disabled={busy} onValuesChange={clearResult} onFinish={run}>
      <div className="k8s-preflight-fields" key={action}><ChangeInputs action={action} />{action === 'helm' && <Form.Item noStyle shouldUpdate>
        {() => <>
        <Form.Item name="chart_id" label="受信 Chart" rules={[{ required: true, message: '请选择受信 Chart' }]}>
          <Select aria-label="受信 Chart" disabled={!helmEnabled} placeholder={helmEnabled ? '选择已登记版本' : '未启用受信 Chart'}
            options={helmCharts.map((chart) => ({ label: `${chart.name} · ${chart.version}`, value: chart.id,
              digest: chart.digest }))}
            />
        </Form.Item></>}
      </Form.Item>}</div>
      <Button type="primary" htmlType="submit" icon={<ListChecks size={16} />}
        disabled={!cluster || unavailable || (action === 'helm' && !helmEnabled)}
        loading={busy}>{action === 'restore' ? '运行恢复预检' : '运行预检'}</Button>
    </Form>
    {error && <Alert type="error" showIcon message={error} />}
    {cluster && result && <PreflightResult result={result} />}
    {cluster && (action === 'backup' || action === 'restore') &&
      <KubernetesBackupRegistry key={`${cluster.id}:${cluster.revision}:${action}`} reload={reload} unavailable={unavailable}
        clusterId={cluster.id} revision={cluster.revision} mode={action} onChanged={clearResult} />}
    {cluster && helmPreview && <section className="k8s-helm-resources" aria-label="Helm 资源预览">
      <h3>资源预览 · {helmPreview.chart.name} {helmPreview.chart.version}</h3>
      <HelmResources items={helmPreview.resources} />
    </section>}
    {action === 'helm' && cluster &&
      <KubernetesHelmApprovals key={`${cluster.id}:${cluster.revision}`} clusterId={cluster.id} revision={cluster.revision}
        reload={reload} unavailable={unavailable} preview={helmPreview} />}
  </section>;
}
