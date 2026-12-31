import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Form, Input, InputNumber, Pagination, Space, Spin, Tag, Tooltip } from 'antd';
import { FileCheck, Plus, RefreshCw } from 'lucide-react';
import { ApiError } from '../api/client';
import { kubernetesRequestError } from '../api/kubernetes';
import {
  listBackups, registerBackup, saveRestoreTarget, verifyBackup, type BackupRegistration, type KubernetesBackup,
} from '../api/kubernetesBackups';
import { ResourceFailure } from '../components/ResourceFailure';
import { denyResource, resourceGeneration, updateResource } from '../hooks/resourceStore';
import { usePagedResource } from '../hooks/usePagedResource';
import { formatPlatformDateTime } from '../utils/platformPreferences';
import { KubernetesColdRecovery, useBackupReload, useColdRecovery } from './KubernetesColdRecovery';

type Fields = Omit<BackupRegistration, 'expected_revision' | 'namespaces'> & { namespaces: string };
const keyPattern = /^[a-zA-Z0-9][a-zA-Z0-9_.-]*(\/[a-zA-Z0-9][a-zA-Z0-9_.-]*)*$/;
const labelPattern = /^[a-z0-9]([a-z0-9-]*[a-z0-9])?$/;
const statuses = {
  registered: ['待校验', 'default'], verified: ['文件校验通过', 'success'], invalid: ['文件校验失败', 'error'],
};

function Registration({ onSubmit, busy, disabled }: { onSubmit: (values: Fields) => void; busy: boolean; disabled: boolean }) {
  return <Form<Fields> layout="vertical" disabled={busy} onFinish={onSubmit}>
    <div className="k8s-preflight-fields">
      <Form.Item name="name" label="备份名称" rules={[{ required: true, pattern: labelPattern }]}>
        <Input maxLength={63} />
      </Form.Item>
      <Form.Item name="storage_key" label="文件相对路径" rules={[{ required: true, pattern: keyPattern }]}>
        <Input maxLength={255} />
      </Form.Item>
      <Form.Item name="namespaces" label="命名空间（逗号分隔）" rules={[{ required: true, validator: (_, value?: string) => {
        const names = (value ?? '').split(/[,，]/).map((part) => part.trim());
        return names.length <= 500 && names.every((name) => name.length <= 63 && labelPattern.test(name))
          ? Promise.resolve() : Promise.reject(new Error('请输入有效的命名空间'));
      } }]}>
        <Input maxLength={32000} />
      </Form.Item>
      <Form.Item name="sha256" label="SHA-256" rules={[{ required: true, pattern: /^[a-fA-F0-9]{64}$/ }]}>
        <Input maxLength={64} />
      </Form.Item>
      <Form.Item name="byte_size" label="文件大小（字节）"
        rules={[{ required: true, type: 'integer', min: 1, max: 2147483647 }]}>
        <InputNumber min={1} max={2147483647} precision={0} />
      </Form.Item>
      <Form.Item name="include_persistent_volumes" valuePropName="checked" initialValue={false}>
        <Checkbox>包含持久卷数据（登记值）</Checkbox>
      </Form.Item>
    </div>
    <Button type="primary" htmlType="submit" loading={busy} disabled={disabled}>保存登记</Button>
  </Form>;
}

function RestoreTarget({ item, busy, disabled, onSubmit }: {
  item: KubernetesBackup; busy: boolean; disabled: boolean; onSubmit: (value: { target_key: string; reason: string }) => void;
}) {
  return <Form layout="vertical" disabled={busy} initialValues={item.restore_target ?? undefined} onFinish={onSubmit}>
    <div className="k8s-preflight-fields">
      <Form.Item name="target_key" label="候选目标标识" rules={[{ required: true, pattern: keyPattern }]}>
        <Input maxLength={255} />
      </Form.Item>
      <Form.Item name="reason" label="登记原因" rules={[{ required: true, whitespace: true }]}>
        <Input maxLength={500} />
      </Form.Item>
    </div>
    <Button htmlType="submit" loading={busy} disabled={disabled}>保存候选目标</Button>
  </Form>;
}

interface RegistryProps {
  clusterId: string; revision: number; mode: 'backup' | 'restore'; onChanged?: () => void;
  reload?: number; unavailable?: boolean;
}

type BackupList = Awaited<ReturnType<typeof listBackups>>;

function Records({ clusterId, revision, mode, onChanged, unavailable, reload = 0 }: RegistryProps) {
  const key = ['kubernetes', 'backups', clusterId, revision];
  const list = usePagedResource(key, (page, signal) => listBackups(clusterId, (page - 1) * 10, signal), {
    volatile: false, staleMs: 10_000, maxAgeMs: 60_000, pageStateKey: `kubernetes:backups:${clusterId}:${revision}`,
  });
  useBackupReload(reload, list.refresh);
  const { data, page, setPage } = list;
  const [editing, setEditing] = useState<string>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const mutation = useRef<AbortController>();

  const revoked = list.error instanceof ApiError && [401, 403, 404, 410].includes(list.error.status);
  const blocked = !!unavailable || busy || !!list.error || list.loading || list.refreshing;
  useEffect(() => () => mutation.current?.abort(), []);
  useEffect(() => {
    if (!revoked) return;
    mutation.current?.abort();
    mutation.current = undefined;
    setEditing(undefined);
    setError('');
    setBusy(false);
  }, [revoked]);

  async function change(action: (signal: AbortSignal) => Promise<KubernetesBackup>, close: boolean) {
    if (blocked || mutation.current) return;
    const controller = new AbortController();
    const generation = resourceGeneration();
    const current = () => !controller.signal.aborted && resourceGeneration() === generation;
    mutation.current = controller;
    setError('');
    setBusy(true);
    try {
      const item = await action(controller.signal);
      if (!current()) return;
      if (close) setEditing(undefined);
      onChanged?.();
      if (data?.items.some((entry) => entry.id === item.id)) {
        updateResource<BackupList>([...key, page], value => ({
          ...value, items: value.items.map(entry => entry.id === item.id ? item : entry),
        }));
      } else {
        setPage(1);
      }
    } catch (reason) {
      if (!current()) return;
      if (reason instanceof ApiError && [401, 403].includes(reason.status)) denyResource('kubernetes', reason);
      else setError(kubernetesRequestError(reason));
    } finally {
      if (mutation.current === controller) mutation.current = undefined;
      if (current()) setBusy(false);
    }
  }

  if (revoked) return <ResourceFailure title="备份记录" {...list} retained={false} />;
  return <section className="k8s-backup-registry" aria-label="备份记录">
    <div className="k8s-helm-approval-heading">
      <h3>备份记录</h3>
      <Space>
      <Tooltip title="刷新备份记录"><Button aria-label="刷新备份记录" size="small" icon={<RefreshCw size={15} />}
        disabled={busy || list.loading} loading={list.refreshing} onClick={() => void list.refresh()} /></Tooltip>
      {mode === 'backup' && <Button icon={<Plus size={16} />} disabled={busy}
        onClick={() => setEditing(editing === 'new' ? undefined : 'new')}>
        {editing === 'new' ? '收起登记' : '登记已有备份'}
      </Button>}
      </Space>
    </div>
    {editing === 'new' && <Registration busy={busy} disabled={blocked} onSubmit={(fields) => void change((signal) =>
      registerBackup(clusterId, {
        ...fields, expected_revision: revision, sha256: fields.sha256.toLowerCase(),
        namespaces: fields.namespaces.split(/[,，]/).map((value) => value.trim()),
      }, signal), true)} />}
    {error && <Alert type="error" showIcon message={error} />}
    <ResourceFailure title="备份记录" {...list} retained={!!data} />
    {list.loading && <Spin aria-label="正在读取备份记录" />}
    {data?.total === 0 && <div>暂无备份记录</div>}
    {data?.items.map((item) => <div key={item.id} className="k8s-backup-row">
      <Space wrap>
        <strong>{item.name}</strong>
        <Tag color={statuses[item.status][1]}>{statuses[item.status][0]}</Tag>
        {item.cluster_revision !== revision && <Tag>旧集群修订</Tag>}
        <span>{item.namespaces.join('、')}</span>
        <Button disabled={blocked} icon={<FileCheck size={15} />}
          onClick={() => void change((signal) => verifyBackup(clusterId, item.id, signal), false)}>校验文件</Button>
        {mode === 'restore' && item.status === 'verified' && item.cluster_revision === revision &&
          <Button disabled={busy} onClick={() => setEditing(editing === item.id ? undefined : item.id)}>
            {editing === item.id ? '收起' : item.restore_target ? '编辑候选目标' : '登记候选目标'}
          </Button>}
      </Space>
      {item.verified_at && <div>校验时间 {formatPlatformDateTime(item.verified_at)}</div>}
      {item.restore_target && <div>候选目标 {item.restore_target.target_key} · 隔离待验证</div>}
      {item.verification_error && <Alert type="error" message={item.verification_error} />}
      {editing === item.id && item.status === 'verified' && <RestoreTarget item={item} busy={busy} disabled={blocked}
        onSubmit={(fields) => void change((signal) => saveRestoreTarget(clusterId, item.id,
          { ...fields, expected_revision: revision }, signal), true)} />}
    </div>)}
    {data && data.total > 10 && <Pagination simple current={page} total={data.total} pageSize={10}
      disabled={busy} onChange={(value) => { setEditing(undefined); setPage(value); }} />}
  </section>;
}

export function KubernetesBackupRegistry(props: RegistryProps) {
  const generation = useRef(resourceGeneration());
  const cold = useColdRecovery(props.clusterId, props.revision, props.reload ?? 0);
  if (generation.current !== resourceGeneration()) return null;
  const obsolete = cold.data?.status === 'invalid' && cold.data.obsolete;
  return <>
    {!obsolete && <Records key={`${props.clusterId}:${props.revision}:${props.mode}`} {...props} />}
    <KubernetesColdRecovery query={cold} />
  </>;
}
