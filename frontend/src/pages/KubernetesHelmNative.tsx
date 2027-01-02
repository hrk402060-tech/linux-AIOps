import { useRef, useState } from 'react';
import { Alert, Button, Input, Segmented, Select, Skeleton, Space, Tag } from 'antd';
import { ListChecks, Package, RefreshCw, Send as SendIcon } from 'lucide-react';
import type { KubernetesCluster } from '../api/kubernetes';
import {
  getHelmState, getHelmTargets, type HelmInput, type HelmMode, type HelmPreview, type HelmRevision, type HelmTarget,
} from '../api/kubernetesHelmNative';
import { ResourceFailure } from '../components/ResourceFailure';
import { useResource } from '../hooks/useResource';
import { actionLabel, HelmNativeOrders, PlanSummary } from './HelmNativeOrders';
import { requestId } from '../api/kubernetesRequestId';
import { useHelmWrite, type Send } from './useHelmWrite';
import './helmNative.css';

type Props = { cluster: KubernetesCluster; unavailable: boolean };
type Editor = { target: HelmTarget; history: HelmRevision[]; disabled: boolean; send: Send; revision: number };

function Application({ input, preview, disabled, send, reset }: {
  input: HelmInput; preview: HelmPreview; disabled: boolean; send: Send; reset: () => void;
}) {
  const [reason, setReason] = useState('');
  const previous = useRef<{ id: string; reason: string }>();
  async function submit() {
    if (previous.current?.reason !== reason) previous.current = { id: requestId(), reason };
    const row = await send('/requests', { ...input, reason: reason.trim(), request_id: previous.current.id,
      preview: preview.digest }, '申请已登记，请另一位管理员核对 Helm 工单。');
    if (row) reset();
  }
  return <>
    <PlanSummary plan={preview} />
    <label>Helm 申请原因<Input value={reason} maxLength={300} disabled={disabled}
      onChange={e => setReason(e.target.value)} placeholder="至少 5 个字符" /></label>
    <div><Button type="primary" icon={<SendIcon size={15} />} onClick={() => void submit()}
      disabled={disabled || reason.trim().length < 5}>提交 Helm 申请</Button></div>
  </>;
}

function Draft({ target, history, disabled, send, revision, mode }: Editor & { mode: HelmMode }) {
  const [version, setVersion] = useState<string>();
  const [values, setValues] = useState('');
  const [prior, setPrior] = useState<number>();
  const [preview, setPreview] = useState<HelmPreview>();
  const chart = mode === 'install' || mode === 'upgrade';
  const input: HelmInput = { expected_revision: revision, target: target.id, mode,
    ...(chart ? { version, values } : mode === 'rollback' ? { revision: prior } : {}) };
  const ready = chart ? !!version : mode !== 'rollback' || !!prior;
  async function inspect() {
    setPreview(undefined);
    setPreview(await send<HelmPreview>('/preview', input));
  }
  return <div className="k8s-helm-approval-form">
    {chart && <>
      <Select aria-label="Chart 版本" placeholder="选择 Chart 版本" value={version} disabled={disabled}
        onChange={value => { setPreview(undefined); setVersion(value); }}
        options={target.versions.map(v => ({ value: v.version,
          label: `${target.chart} ${v.version} · ${v.source === 'local' ? '本地' : '仓库'}` }))} />
      <label>自定义 values<Input.TextArea value={values} rows={4} disabled={disabled} maxLength={32768}
        autoComplete="off" placeholder="YAML 或 JSON，留空使用 Chart 默认值"
        onChange={e => { setPreview(undefined); setValues(e.target.value); }} /></label>
    </>}
    {mode === 'rollback' && <Select aria-label="回退到修订" disabled={disabled} value={prior} placeholder="选择历史修订"
      onChange={value => { setPreview(undefined); setPrior(value); }}
      options={history.slice(0, -1).filter(row => row.status === 'superseded').map(row => ({
        value: row.revision, label: `修订 ${row.revision} · ${row.version}`,
      }))} />}
    {mode === 'uninstall' && <Alert showIcon type="warning" message="卸载将删除本次发布管理的资源和发布历史。" />}
    <div><Button icon={<ListChecks size={15} />} disabled={disabled || !ready}
      onClick={() => void inspect()}>预检清单</Button></div>
    {preview && (target.writable
      ? <Application input={input} preview={preview} disabled={disabled} send={send} reset={() => setPreview(undefined)} />
      : <PlanSummary plan={preview} />)}
  </div>;
}

function Editor({ history, ...rest }: Editor) {
  const [mode, setMode] = useState<HelmMode>(history.length ? 'upgrade' : 'install');
  const latest = history.at(-1);
  const actions: HelmMode[] = latest ? ['upgrade', 'rollback', 'uninstall'] : ['install'];
  return <>
    {!rest.target.writable && <Tag>仅可预检</Tag>}
    {!latest ? <p>尚未安装</p> : <details>
      <summary>修订 {latest.revision} · 版本 {latest.version} · {latest.status}</summary>
      <ul className="k8s-helm-resource-list">
        {history.map(row => <li key={row.revision}>#{row.revision} · {row.version} · {row.status}</li>)}
      </ul>
    </details>}
    {latest && latest.status !== 'deployed' ? <Alert type="warning" message="当前发布状态不允许变更，请先核对工单。" /> : <>
      <Segmented<HelmMode> options={actions.map(value => ({ value, label: actionLabel[value],
        disabled: value === 'rollback' && !history.some(row => row.status === 'superseded') }))}
        disabled={rest.disabled} value={mode} onChange={setMode} />
      <Draft key={mode} mode={mode} history={history} {...rest} />
    </>}
  </>;
}

function Manager({ cluster, unavailable }: Props) {
  const { id, revision } = cluster;
  const [selected, setSelected] = useState<string>();
  const { notice, send, busy } = useHelmWrite(id);
  const options = { staleMs: 0, maxAgeMs: 30_000, volatile: true };
  const catalog = useResource(['kubernetes', 'native-targets', id, revision], signal => getHelmTargets(id, signal), options);
  const target = catalog.data?.items.find(item => item.id === selected);
  const state = useResource(['kubernetes', 'native-status', id, revision, selected ?? '', JSON.stringify(target ?? {})],
    signal => getHelmState(id, target!.id, signal), { ...options, enabled: !!target });
  const disabled = unavailable || busy || catalog.refreshing || !!catalog.error;
  return <section aria-label="原生 Helm 发布" className="k8s-helm-approvals">
    <ResourceFailure title="受信 Chart 目录" {...catalog} retained={!!catalog.data} />
    {catalog.loading && <Skeleton active title={false} paragraph={{ rows: 1 }} />}
    {catalog.data?.items.length === 0 && <Alert type="info" message="本集群尚未配置受信 Chart" showIcon />}
    {!!catalog.data?.items.length && <Space wrap>
      <Select aria-label="Helm 发布目标" placeholder="选择命名空间和发布" disabled={disabled}
        value={target?.id} onChange={setSelected} className="k8s-operation-select"
        options={catalog.data.items.map(item => ({ value: item.id, label: `${item.namespace}/${item.release} · ${item.chart}` }))} />
      {target && <Button icon={<RefreshCw size={15} />} onClick={() => void state.refresh()}
        loading={state.refreshing} disabled={disabled || state.loading}>刷新发布状态</Button>}
    </Space>}
    <ResourceFailure title="Helm 发布状态" {...state} retained={!!state.data} />
    {state.loading && <Skeleton active title={false} paragraph={{ rows: 2 }} />}
    {target && state.data && <Editor key={`${selected}:${JSON.stringify(state.data.history.at(-1))}`}
      disabled={disabled || state.refreshing || !!state.error} target={target} revision={revision}
      history={state.data.history} send={send} />}
    {notice && <Alert type={notice.type} showIcon message={notice.text} />}
    <HelmNativeOrders id={id} disabled={disabled} send={send} />
  </section>;
}

export function KubernetesHelmNative(props: Props) {
  const [open, setOpen] = useState(false);
  return <section className="helm-native">
    <Button icon={<Package size={15} />} aria-expanded={open} disabled={props.unavailable && !open}
      onClick={() => setOpen(!open)}>Helm Chart 管理</Button>
    {open && <Manager {...props} />}
  </section>;
}
