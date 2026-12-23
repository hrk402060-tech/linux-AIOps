import { formatPlatformDateTime } from '../utils/platformPreferences';
import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Empty, Input, Modal, Skeleton, Space, Table, Tag } from 'antd';
import { History, RefreshCw } from 'lucide-react';
import { getProviderConfigs, saveProviderConfig, setProviderEnabled, testProviderConnection, validateProviderConfig } from '../api/ai-agent';
import { getAIProviderAudit, type AuditLogEntry } from '../api/audit-log';
import type { AgentProvider } from '../types/ai-agent';
import { useResource } from '../hooks/useResource';
import { usePagedResource } from '../hooks/usePagedResource';
import { LastSuccessfulRead } from './ResourceFailure';

export function AIProvidersPanel() {
  const configs = useResource(['agent', 'providers', 'config'], getProviderConfigs, { volatile: true });
  const ready = !!configs.data && !configs.error;
  const loading = configs.loading || configs.refreshing;
  const [working, setWorking] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [target, setTarget] = useState<AgentProvider | null>(null);
  const [apiKey, setApiKey] = useState('');
  const [auditOpen, setAuditOpen] = useState(false);
  const audit = usePagedResource(['audit-log', 'providers'], getAIProviderAudit,
    { enabled: auditOpen, maxAgeMs: 30_000 });
  const mounted = useRef(true);
  const mutation = useRef(false);
  const denied = configs.error && 'status' in configs.error && [401, 403].includes(Number(configs.error.status));
  useEffect(() => {
    if (denied) { setTarget(null); setApiKey(''); setAuditOpen(false); }
  }, [denied]);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const mutate = async (request: () => Promise<unknown>, success: string) => {
    if (!ready || loading || mutation.current) return;
    mutation.current = true; setWorking(true); setError(''); setNotice('');
    try {
      await request();
      if (!mounted.current) return;
      setNotice(success);
    } catch (cause) {
      if (mounted.current) setError(cause instanceof Error ? cause.message : '模型配置操作失败');
    } finally { mutation.current = false; if (mounted.current) setWorking(false); }
  };
  const save = async () => {
    if (!target || apiKey.trim().length < 8 || apiKey.trim().length > 400) return;
    const provider = target;
    await mutate(async () => {
      await saveProviderConfig(provider.id, apiKey.trim(), provider.enabled ?? false);
      if (mounted.current) { setApiKey(''); setTarget(null); }
    }, '漏洞模型密钥已加密保存。');
  };
  const blocked = !ready || loading || working;
  return <section className="user-management" aria-label="漏洞模型配置">
    <div className="panel-heading"><div><strong>漏洞模型配置</strong><span>本地研判及外部提供商密钥</span></div><Space>
      <Button icon={<History size={16} />} disabled={!!denied} onClick={() => setAuditOpen(true)}>AI 配置审计</Button>
      <Button aria-label="刷新漏洞模型配置" icon={<RefreshCw size={16} />} loading={loading} disabled={working}
        onClick={() => { setError(''); void configs.refresh(); }} /></Space></div>
    {configs.error || error ? <Alert type="error" showIcon message={configs.error?.message ?? error} /> : null}
    {notice ? <Alert type="success" showIcon message={notice} /> : null}
    <div className="table-frame"><Table<AgentProvider> rowKey="id" size="small" dataSource={configs.data}
      locale={{ emptyText: configs.loading ? <Skeleton active /> : configs.error ? null : '暂无模型配置' }}
      pagination={false} scroll={{ x: 760 }} columns={[
      { title: '模型提供商', dataIndex: 'name' },
      { title: '推理状态', render: (_, item) => <Tag color={item.status === 'ready' ? 'green' : 'default'}>{item.kind === 'local' ? '本地就绪' : item.status === 'ready' ? '允许调用' : '不可用'}</Tag> },
      { title: '配置状态', render: (_, item) => item.kind === 'local' ? '无需密钥' : item.configured ? item.enabled ? '已保存、已启用' : '已保存、已停用' : '尚未配置' },
      { title: '已存密钥', render: (_, item) => item.api_key_masked ?? '-' },
      { title: '操作', render: (_, item) => item.kind === 'external' ? <Space wrap>
        <Button disabled={blocked} onClick={() => { setTarget(item); setApiKey(''); }}>配置密钥</Button>
        <Button disabled={blocked || !item.configured} onClick={() => void mutate(() => validateProviderConfig(item.id), '已存密钥可解密，未验证模型连接。')}>校验已存密钥</Button>
        <Button disabled={blocked || !item.configured} onClick={() => void mutate(() => testProviderConnection(item.id), '模型已返回有效测试响应。')}>测试连接</Button>
        <Button aria-label={item.enabled ? '停用' : '启用'} disabled={blocked || !item.configured} onClick={() => void mutate(() => setProviderEnabled(item.id, !item.enabled), item.enabled ? '模型配置已停用。' : '模型配置已启用。')}>{item.enabled ? '停用' : '启用'}</Button>
      </Space> : null },
    ]} /></div>
    <Modal title={`配置 ${target?.name ?? ''} 密钥`} open={target !== null} onCancel={() => { if (!working) { setTarget(null); setApiKey(''); } }} onOk={() => void save()} okText="加密保存" cancelText="取消" confirmLoading={working} okButtonProps={{ disabled: blocked || apiKey.trim().length < 8 || apiKey.trim().length > 400 }} cancelButtonProps={{ disabled: working }} maskClosable={!working} destroyOnHidden>
      <Input.Password aria-label="漏洞模型 API Key" autoComplete="new-password" maxLength={400} value={apiKey} disabled={working} onChange={(event) => setApiKey(event.target.value)} />
    </Modal>
    <Modal title="AI 配置审计" open={auditOpen && !denied} onCancel={() => setAuditOpen(false)} footer={null} width={780}>
      {audit.error ? <Alert type={audit.data ? 'warning' : 'error'} message={audit.error.message}
        description={audit.data && <LastSuccessfulRead updatedAt={audit.updatedAt} source={`第 ${audit.page} 页`} />}
        action={<Button aria-label="重试配置审计" onClick={() => void audit.refresh()}>重试</Button>} /> : null}
      <Table<AuditLogEntry> rowKey="id" size="small" dataSource={audit.data?.items} scroll={{ x: 720 }}
        pagination={audit.data ? { current: audit.page, total: audit.data.total, pageSize: 8, showSizeChanger: false, onChange: audit.setPage } : false}
        locale={{ emptyText: audit.loading ? <Skeleton active /> : audit.error ? null : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无配置审计记录" /> }} columns={[
        { title: '提供商', dataIndex: 'target', width: 150 },
        { title: '动作', dataIndex: 'action', width: 110, render: (value: string) => <Tag>{({ configured: '配置', validated: '校验', enabled: '启用', disabled: '停用', cleared: '清除密钥', tested: '连接成功', test_failed: '连接失败' } as Record<string, string>)[value] ?? value}</Tag> },
        { title: '操作人', dataIndex: 'operator', width: 130 }, { title: '详情', dataIndex: 'detail' },
        { title: '时间', dataIndex: 'occurred_at', width: 180, render: (value: string) => formatPlatformDateTime(value) },
      ]} />
    </Modal>
  </section>;
}
