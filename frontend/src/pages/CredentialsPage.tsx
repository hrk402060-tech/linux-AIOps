import { platformDateTimeOptions } from '../utils/platformPreferences';
import { useId, useLayoutEffect, useMemo, useState } from 'react';
import {
  Button,
  Empty,
  Input,
  message,
  Popconfirm,
  Segmented,
  Table,
  Tag,
  Tooltip,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { KeyRound, KeySquare, Pencil, Plus, RefreshCw, Search, Trash2 } from 'lucide-react';

import { createCredential, deleteCredential, getCredentials, updateCredential } from '../api/credentials';
import { CredentialFormDrawer } from '../components/CredentialFormDrawer';
import { ResourceFailure } from '../components/ResourceFailure';
import { useResource } from '../hooks/useResource';
import { resourceGeneration, updateResource } from '../hooks/resourceStore';
import type { Credential, CredentialCreate, CredentialType, CredentialUpdate } from '../types/credential';

type FilterType = 'all' | CredentialType;

function formatDate(value: string | null): string {
  if (!value) return '从未使用';
  return new Intl.DateTimeFormat('zh-CN', platformDateTimeOptions({ dateStyle: 'medium', timeStyle: 'short' })).format(new Date(value));
}

export function CredentialsPage() {
  const key = ['credentials', useId()];
  const { data: items, error, loading, refreshing, refresh, updatedAt } = useResource(key, getCredentials, { volatile: true });
  const [scope] = useState(resourceGeneration);
  const denied = scope !== resourceGeneration() || (!!error && 'status' in error && (error.status === 401 || error.status === 403));
  const [submitting, setSubmitting] = useState(false);
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState<FilterType>('all');
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [editing, setEditing] = useState<Credential | null>(null);
  const [messageApi, contextHolder] = message.useMessage();

  useLayoutEffect(() => {
    if (denied) { setDrawerOpen(false); setEditing(null); setQuery(''); }
  }, [denied]);

  const filtered = useMemo(() => items?.filter((item) => {
    const matchesType = filter === 'all' || item.credential_type === filter;
    const keyword = query.trim().toLowerCase();
    const matchesQuery = !keyword || `${item.name} ${item.username}`.toLowerCase().includes(keyword);
    return matchesType && matchesQuery;
  }), [filter, items, query]);

  const save = async (payload: CredentialCreate | CredentialUpdate) => {
    setSubmitting(true);
    try {
      if (editing) await updateCredential(editing.id, payload as CredentialUpdate);
      else await createCredential(payload as CredentialCreate);
      messageApi.success(editing ? '凭据已更新' : '凭据已创建');
      setDrawerOpen(false);
      setEditing(null);
    } catch (error) { messageApi.error(error instanceof Error ? error.message : '保存失败'); }
    finally { setSubmitting(false); }
  };

  const remove = async (item: Credential) => {
    try {
      await deleteCredential(item.id);
      updateResource<Credential[]>(key, (current) => current.filter((credential) => credential.id !== item.id));
      messageApi.success('凭据已删除');
    } catch (error) { messageApi.error(error instanceof Error ? error.message : '删除失败'); }
  };

  const columns: ColumnsType<Credential> = [
    { title: '名称', dataIndex: 'name', key: 'name', render: (name: string, item) => <div className="credential-name"><span className="credential-icon">{item.credential_type === 'password' ? <KeyRound size={17} /> : <KeySquare size={17} />}</span><strong>{name}</strong></div> },
    { title: '认证方式', dataIndex: 'credential_type', key: 'type', width: 130, render: (type: CredentialType) => <Tag color={type === 'password' ? 'green' : 'gold'}>{type === 'password' ? '密码' : 'SSH 私钥'}</Tag> },
    { title: '登录用户', dataIndex: 'username', key: 'username' },
    { title: '密钥', dataIndex: 'secret_mask', key: 'secret', width: 120, render: (mask: string) => <code className="secret-mask">{mask}</code> },
    { title: '关联资产', dataIndex: 'asset_count', key: 'assets', width: 100, render: (count: number) => `${count} 台` },
    { title: '最近使用', dataIndex: 'last_used_at', key: 'lastUsed', width: 180, render: formatDate },
    { title: '操作', key: 'actions', width: 104, align: 'right', render: (_, item) => <div className="row-actions"><Tooltip title="编辑"><Button type="text" icon={<Pencil size={17} />} aria-label={`编辑 ${item.name}`} onClick={() => { setEditing(item); setDrawerOpen(true); }} /></Tooltip><Popconfirm title="删除凭据" description="删除后无法恢复。" okText="删除" cancelText="取消" okButtonProps={{ danger: true }} onConfirm={() => remove(item)}><Tooltip title="删除"><Button type="text" danger icon={<Trash2 size={17} />} aria-label={`删除 ${item.name}`} /></Tooltip></Popconfirm></div> },
  ];

  const passwordCount = items?.filter((item) => item.credential_type === 'password').length;

  return (
    <section className="credentials-page">
      {contextHolder}
      <div className="page-heading"><div><h1>连接凭据</h1><p className="page-subtitle">管理 SSH 登录凭据与加密版本，按资产或用户名快速检索。</p></div><Button type="primary" disabled={denied} icon={<Plus size={17} />} onClick={() => { setEditing(null); setDrawerOpen(true); }}>新建凭据</Button></div>
      <div className="metric-band">
        <div><span>凭据总数</span><strong>{items?.length ?? '—'}</strong></div>
        <div><span>密码认证</span><strong>{passwordCount ?? '—'}</strong></div>
        <div><span>私钥认证</span><strong>{items && passwordCount !== undefined ? items.length - passwordCount : '—'}</strong></div>
        <div><span>加密版本</span><strong className="metric-text">{items?.[0]?.key_version ?? '—'}</strong></div>
      </div>
      <ResourceFailure title="凭据列表" error={error} retained={!!items} updatedAt={updatedAt} refresh={refresh} />
      <div className="table-toolbar">
        <Input allowClear prefix={<Search size={16} />} placeholder="搜索名称或用户" value={query} onChange={(event) => setQuery(event.target.value)} />
        <Segmented value={filter} onChange={(value) => setFilter(value as FilterType)} options={[{ label: '全部', value: 'all' }, { label: '密码', value: 'password' }, { label: 'SSH 私钥', value: 'private_key' }]} />
        <Tooltip title="刷新"><Button icon={<RefreshCw size={17} />} aria-label="刷新" loading={loading || refreshing} onClick={() => void refresh()} /></Tooltip>
      </div>
      <div className="table-frame">
        <Table<Credential> rowKey="id" columns={columns} dataSource={filtered} loading={loading} pagination={{ pageSize: 10, showSizeChanger: false }} locale={{ emptyText: !items ? null : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无凭据"><Button type="primary" icon={<Plus size={16} />} onClick={() => setDrawerOpen(true)}>新建凭据</Button></Empty> }} scroll={{ x: 900 }} />
      </div>
      {!denied ? <CredentialFormDrawer open={drawerOpen} credential={editing} submitting={submitting} onClose={() => { setDrawerOpen(false); setEditing(null); }} onSubmit={save} /> : null}
    </section>
  );
}
