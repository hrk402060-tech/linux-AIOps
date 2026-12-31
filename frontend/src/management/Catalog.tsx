import { useState } from 'react';
import { Button, Dropdown, Form, Input, Modal, Select, Space, Table, Tag } from 'antd';
import { ChevronDown, Pencil, Plus, Search } from 'lucide-react';
import { usePageState, useResource } from '../hooks/useResource';
import type { CmdbEntityPayload, CmdbEntityRow, CmdbEntityType, CmdbTreeResponse, CmdbLifecycleStatus } from '../types/cmdb';
import { Failure, Panel } from './Panel';
import { read, request, useSubmit } from './request';

const labels = { business: '业务系统', application: '应用', service: '服务', api: 'API' };
const routes = { business: 'businesses', application: 'applications', service: 'services', api: 'apis' };
const states = { active: '启用', disabled: '停用', archived: '归档' };
const kinds = Object.keys(labels) as CmdbEntityType[];

function flatten({ businesses }: CmdbTreeResponse): CmdbEntityRow[] {
  const rows: CmdbEntityRow[] = [];
  for (const business of businesses) {
    rows.push({ key: business.id, type: 'business', entity: business, business, depth: 0 });
    for (const application of business.applications) {
      rows.push({ key: application.id, type: 'application', entity: application, business, application, depth: 1 });
      for (const service of application.services) {
        rows.push({ key: service.id, type: 'service', entity: service, business, application, service, depth: 2 });
        for (const api of service.apis) {
          rows.push({ key: api.id, type: 'api', entity: api, business, application, service, api, depth: 3 });
        }
      }
    }
  }
  return rows;
}

type Selection = { type: CmdbEntityType; row?: CmdbEntityRow; status?: CmdbLifecycleStatus };
export function Catalog({ admin, writable }: { admin: boolean; writable: boolean }) {
  const query = useResource(['cmdb', 'tree'], read<CmdbTreeResponse>('cmdb/tree?lifecycle=all'), { maxAgeMs: 60_000 });
  const [selected, select] = useState<Selection>();
  const [text, search] = usePageState('cmdb:search', '');
  const [page, setPage] = usePageState('cmdb:page', 1);
  const rows = query.data ? flatten(query.data) : [];
  const found = text.trim() ? rows.filter(({ entity }) => `${entity.name} ${entity.code}`
    .toLowerCase().includes(text.trim().toLowerCase())) : rows;
  const locked = !query.data || !!query.error || query.refreshing;
  const menu = kinds.map((key, index) => ({ key, label: labels[key],
    disabled: index > 0 && !rows.some(row => row.type === kinds[index - 1] && row.entity.lifecycle_status === 'active') }));
  return <Panel title="业务目录" query={query} tools={<>
    <Input allowClear placeholder="搜索名称或编码" prefix={<Search size={16} />} style={{ width: 220 }}
      value={text} onChange={e => { search(e.target.value); setPage(1); }} />
    {writable && <Dropdown disabled={locked} trigger={['click']} menu={{ items: menu, onClick: ({ key }) =>
      select({ type: key as CmdbEntityType }) }}><Button type="primary" icon={<Plus size={16} />}>新建<ChevronDown size={14} /></Button></Dropdown>}
  </>}>
    {query.data && <Table<CmdbEntityRow> rowKey="key" scroll={{ x: 800 }} dataSource={found}
      pagination={{ pageSize: 20, showSizeChanger: false, current: page, onChange: setPage }} columns={[
        { title: '名称', render: (_, row) => <strong style={{ paddingLeft: row.depth * 18 }}>{row.entity.name}</strong> },
        { title: '类型', render: (_, row) => labels[row.type] }, { title: '编码', render: (_, row) => row.entity.code },
        { title: '说明', render: (_, row) => row.api ? `${row.api.http_method} ${row.api.path}` : row.entity.description || '—' },
        { title: '状态', render: (_, row) => <Tag>{states[row.entity.lifecycle_status]}</Tag> },
        { title: '操作', hidden: !writable, render: (_, row) =>
          <RowActions admin={admin} row={row} select={select} locked={locked} /> },
      ]} />}
    {query.data && selected && <Editor selection={selected} data={query.data} close={() => select(undefined)} />}
  </Panel>;
}

function RowActions({ admin, row, select, locked }: { admin: boolean; row: CmdbEntityRow;
  select: (next: Selection) => void; locked: boolean }) {
  const current = row.entity.lifecycle_status;
  const items = (Object.keys(states) as CmdbLifecycleStatus[]).filter(key => key !== current && (admin || key !== 'archived'))
    .map(key => ({ key, label: states[key] }));
  if (current === 'archived' && !admin) return null;
  return <Space>
    {current !== 'archived' && <Button type="link" icon={<Pencil size={14} />} disabled={locked}
      onClick={() => select({ type: row.type, row })}>编辑</Button>}
    <Dropdown disabled={locked} trigger={['click']} menu={{ items, onClick: ({ key }) =>
      select({ type: row.type, row, status: key as CmdbLifecycleStatus }) }}>
      <Button>变更状态<ChevronDown size={14} /></Button>
    </Dropdown>
  </Space>;
}

function Editor({ selection, data, close }: { selection: Selection; data: CmdbTreeResponse; close: () => void }) {
  const { type, row, status } = selection;
  const [reason, setReason] = useState('');
  const action = useSubmit();
  const [form] = Form.useForm<CmdbEntityPayload>();
  const submit = async (values?: CmdbEntityPayload) => {
    const payload = status ? { lifecycle_status: status, lifecycle_reason: reason.trim() } : { ...values };
    const suffix = row ? `/${encodeURIComponent(row.entity.id)}` : '';
    await action.submit(signal => request(`cmdb/${routes[type]}${suffix}`, row ? 'PATCH' : 'POST', payload, signal), close);
  };
  const cancel = () => { if (!action.pending) close(); };
  return status ? <Modal open title={`${states[status]} · ${row?.entity.name}`} onCancel={cancel}
    okButtonProps={{ disabled: !reason.trim() }} onOk={() => void submit()} confirmLoading={action.pending}>
    <Failure error={action.error} />
    <Input.TextArea aria-label="变更原因" placeholder="变更原因" maxLength={255} value={reason} onChange={e => setReason(e.target.value)} />
  </Modal> : <Modal open title={`${row ? '编辑' : '新建'}${labels[type]}`} onCancel={cancel}
    okText="保存" onOk={form.submit} confirmLoading={action.pending}>
    <Failure error={action.error} />
    <Form layout="vertical" form={form} initialValues={row?.entity ?? { http_method: 'GET', service_type: 'api' }}
      onFinish={submit} disabled={action.pending}>
      {!row && type !== 'business' && <Parent type={type} data={data} />}
      <Form.Item name="name" label="名称" rules={[{ required: true, whitespace: true }]}><Input maxLength={120} /></Form.Item>
      <Form.Item name="code" label="编码" rules={[{ required: true, pattern: /^[A-Za-z0-9][\w.-]{0,63}$/,
        message: '以字母或数字开头，可含短横线、点和下划线' }]}><Input maxLength={64} /></Form.Item>
      {type === 'service' && <Form.Item name="service_type" label="服务类型" rules={[{ required: true }]}>
        <Select options={['api', 'web', 'worker', 'database', 'middleware', 'other'].map(value => ({ value }))} />
      </Form.Item>}
      {type === 'api' && <>
        <Form.Item name="http_method" label="HTTP 方法" rules={[{ required: true }]}>
          <Select options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'].map(value => ({ value }))} />
        </Form.Item>
        <Form.Item name="path" label="路径" rules={[{ required: true, pattern: /^\//, message: '路径必须以 / 开头' }]}>
          <Input maxLength={500} />
        </Form.Item>
      </>}
      <Form.Item name="description" label="说明"><Input.TextArea maxLength={2000} /></Form.Item>
    </Form>
  </Modal>;
}

function Parent({ type, data }: { type: Exclude<CmdbEntityType, 'business'>; data: CmdbTreeResponse }) {
  const parent = { application: 'business', service: 'application', api: 'service' } as const;
  const rows = flatten(data).filter(row => row.type === parent[type] && row.entity.lifecycle_status === 'active');
  return <Form.Item name={`${parent[type]}_id`} label={`所属${labels[parent[type]]}`} rules={[{ required: true }]}>
    <Select showSearch optionFilterProp="label"
      options={rows.map(({ entity }) => ({ value: entity.id, label: `${entity.name} · ${entity.code}` }))} />
  </Form.Item>;
}
