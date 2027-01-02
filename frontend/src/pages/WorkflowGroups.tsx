import { useState } from 'react';
import { Alert, Button, Checkbox, Input, Pagination, Skeleton, Tag } from 'antd';
import { Check, ListChecks, RefreshCw } from 'lucide-react';
import { ASSET_PAGE_SIZE, assetListResourceKey, defaultAssetListFilters, getAssetsPage } from '../api/assets';
import { getWorkflowData, workflowDomain, type Batch, type Command, type Step, type Target } from '../api/automation-workflows';
import { useResource } from '../hooks/useResource';
import { formatPlatformDateTime } from '../utils/platformPreferences';

interface Editor {
  step: Step; scope: string; change: (update: Partial<Step>) => void;
}

export function GroupSelector({ step, scope, change }: Editor) {
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const [names, setNames] = useState<Record<string, string>>({});
  const filters = { ...defaultAssetListFilters, lifecycle: 'enabled', query: search };
  const targets = useResource([...assetListResourceKey(filters, page), 'workflow', scope],
    signal => getAssetsPage(filters, page, signal), { volatile: true, staleMs: 0, maxAgeMs: 60_000 });
  const ids = step.asset_ids ?? [];
  const remove = (key: string) => change({ asset_ids: ids.filter(id => id !== key) });
  return <div className="wf-group">
    <div className="wf-fields">
      <label>目标分组<Input aria-label="目标分组" value={step.group_name ?? ''} maxLength={100}
        onChange={e => change({ group_name: e.target.value })} /></label>
      <label>可选资产<Input.Search aria-label="检索分组资产" placeholder="名称或地址" allowClear
        onSearch={value => { setSearch(value.trim()); setPage(1); }} /></label>
    </div>
    {targets.error && <Alert type="warning" message={targets.error.message}
      action={<Button onClick={() => void targets.refresh()}>重试</Button>} />}
    {targets.loading && <Skeleton active paragraph={{ rows: 2 }} />}
    <div className="wf-targets">
      {targets.data?.items.map(asset => <Checkbox key={asset.id} checked={ids.includes(asset.id)}
        disabled={!!targets.error || (!ids.includes(asset.id) && ids.length >= 20)}
        onChange={event => {
          if (!event.target.checked) return remove(asset.id);
          setNames(prev => ({ ...prev, [asset.id]: asset.name }));
          change({ asset_ids: [...ids, asset.id] });
        }}>{asset.name} · {asset.host} · {asset.group_name}</Checkbox>)}
      {targets.data?.total === 0 && <small>没有匹配的启用资产</small>}
    </div>
    {targets.data && <Pagination size="small" simple hideOnSinglePage pageSize={ASSET_PAGE_SIZE}
      total={targets.data.total} current={page} onChange={setPage} />}
    <div className="wf-tools">
      <strong>已选 {ids.length}/20</strong>
      {ids.map(id => <Tag key={id} closable onClose={() => remove(id)}>
        {names[id] ?? targets.data?.items.find(item => item.id === id)?.name ?? id}
      </Tag>)}
    </div>
  </div>;
}

function GroupPreview({ before, group }: { before: Target[]; group: string }) {
  return <ul className="wf-changes">{before.map(target => <li key={target.id}>
    <span>{target.name} · {target.host}</span>
    <strong>{target.group_name === group ? `${group}（不变）` : `${target.group_name} → ${group}`}</strong>
  </li>)}</ul>;
}

interface Props {
  id: string; version: number; scope: string; step: Step; disabled: boolean; send: (value: Command) => void;
}

export function GroupReview({ id, version, scope, disabled, send, step }: Props) {
  const [open, setOpen] = useState(false);
  const preview = useResource([workflowDomain, scope, 'targets', id, version],
    signal => getWorkflowData<Target[]>(`/${id}/targets`, signal),
    { enabled: open, volatile: true, staleMs: 0, maxAgeMs: 60_000 });
  const data = preview.data;
  const valid = data && data.length > 0 && data.length === step.asset_ids?.length
    && data.every((item, index) => item.id === step.asset_ids?.[index]);
  if (!open) return <Button aria-label="核对分组变更" disabled={disabled} icon={<ListChecks size={15} />}
    onClick={() => setOpen(true)}>核对分组变更</Button>;
  return <div className="wf-group">
    <strong>核对目标 · 后续失败或终止时自动尝试恢复原分组</strong>
    {preview.loading && <Skeleton active paragraph={{ rows: 2 }} />}
    {preview.error && <Alert type="warning" message={preview.error.message} />}
    {!preview.error && data && !valid && <Alert type="error" message="预览与目标不一致，请刷新核对" />}
    {!preview.error && valid && <GroupPreview before={data} group={step.group_name!} />}
    <div className="wf-tools">
      <Button disabled={disabled} onClick={() => setOpen(false)}>收起</Button>
      <Button disabled={disabled} aria-label="刷新分组预览" loading={preview.refreshing} icon={<RefreshCw size={15} />}
        onClick={() => void preview.refresh()}>刷新预览</Button>
      {!preview.error && valid && <Button disabled={disabled || preview.refreshing} aria-label="确认批量分组"
        type="primary" icon={<Check size={15} />} onClick={() => {
          setOpen(false);
          send({ action: 'apply', step_id: step.id, targets: data });
        }}>确认变更 {data.length} 台</Button>}
    </div>
  </div>;
}

export function GroupReceipt({ batch }: { batch: Batch }) {
  const conflict = batch.status === 'conflict';
  const message = conflict ? '回退冲突：目标版本已变更或不可用，未覆盖任何资产，请人工核对'
    : batch.status === 'rolled_back' ? '已自动恢复原分组' : '批量分组已生效';
  return <div className="wf-group">
    <Alert type={conflict ? 'error' : batch.status === 'rolled_back' ? 'warning' : 'success'} showIcon message={message} />
    <small>{formatPlatformDateTime(batch.at)} · {batch.actor} 确认变更
      {batch.reverted_at && ` · ${formatPlatformDateTime(batch.reverted_at)} · ${batch.reverted_by} 触发回退`}</small>
    <details open={conflict}>
      <summary>变更明细 · {batch.before.length} 台</summary>
      <GroupPreview before={batch.before} group={batch.after[0].group_name} />
    </details>
  </div>;
}
