import { useState } from 'react';
import { Alert, Button, Empty, Modal, Pagination, Skeleton } from 'antd';
import { Plus, RefreshCw, Workflow } from 'lucide-react';
import { statuses } from '../api/automation-workflows';
import { LastSuccessfulRead } from '../components/ResourceFailure';
import { WorkflowEditor } from './WorkflowEditor';
import { WorkflowRun } from './WorkflowRun';
import { pageSize, useWorkflows } from './useWorkflows';
import './automation-workflows.css';

function Panel({ scope }: { scope: string }) {
  const { list, detail, id, item, page, draft, edit, select, paginate, write, denied,
    save, send, refresh } = useWorkflows(scope);
  const disabled = write.busy || !!list.error || !!detail.error || list.loading;
  return <div className="wf-panel">
    {write.error && <Alert type="error" message={write.error} showIcon />}
    {(list.error || detail.error) && <Alert type="warning" showIcon message={(list.error || detail.error)?.message}
      description={denied ? '权限已变更。如有未结束的分组操作，请由其他管理员核对变更明细和回退状态。'
        : <LastSuccessfulRead source="流程" updatedAt={list.error ? list.updatedAt : detail.updatedAt} />}
      action={<Button onClick={refresh}>重试</Button>} />}
    {!denied && <div className="wf-columns">
      <aside>
        <div className="wf-tools">
          <Button icon={<Plus size={15} />} aria-label="新建流程" disabled={disabled || draft !== undefined}
            onClick={() => { write.clear(); edit(null); }}>新建流程</Button>
          <Button icon={<RefreshCw size={15} />} aria-label="刷新流程" loading={list.refreshing || detail.refreshing}
            disabled={write.busy} onClick={refresh} />
        </div>
        {list.loading && <Skeleton active />}
        {list.data?.items.map(row => <button type="button" className="wf-select" key={row.id}
          disabled={write.busy || draft !== undefined} aria-pressed={draft === undefined && row.id === id}
          onClick={() => select(row.id)}><strong>{row.name}</strong><small>{statuses[row.status]}</small></button>)}
        {list.data && <Pagination simple size="small" hideOnSinglePage total={list.data.total} pageSize={pageSize}
          current={page} onChange={paginate} disabled={write.busy || draft !== undefined} />}
      </aside>
      <div className="wf-main">
        {draft !== undefined
          ? <WorkflowEditor scope={scope} source={draft ?? undefined} busy={write.busy} disabled={disabled} submit={save} close={() => select(id)} />
          : item ? <WorkflowRun key={item.id} item={item} scope={scope} disabled={disabled} send={send}
            duplicate={() => { write.clear(); edit(item); }} />
            : detail.loading || list.loading ? <Skeleton active />
              : list.data?.total === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无流程" />}
      </div>
    </div>}
  </div>;
}

export function AutomationWorkflows({ scope }: { scope: string }) {
  const [open, setOpen] = useState(false);
  return <>
    <Button icon={<Workflow size={16} />} aria-label="流程编排" onClick={() => setOpen(true)}>流程编排</Button>
    {open && <Modal title="流程编排" width={1040} open onCancel={() => setOpen(false)}
      maskClosable={false} footer={null}><Panel scope={scope} /></Modal>}
  </>;
}
