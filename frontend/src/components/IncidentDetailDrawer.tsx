import { formatPlatformDateTime, usePlatformTimezone } from '../utils/platformPreferences';
import { platformDateTimeToUtc } from '../utils/platformDateFilters';
import { ApiError } from '../api/client';
import { useLayoutEffect, useRef, useState } from 'react';
import { Alert, Button, Drawer, Form, Input, Modal, Select, Skeleton, Space, Table, Tag, Timeline, message } from 'antd';
import { Plus, RefreshCw } from 'lucide-react';
import {
  createIncidentTicket,
  updateIncidentTicket, type Incident, type IncidentSeverity, type IncidentTicket,
  type IncidentTicketStatus,
} from '../api/incidents';
import type { ExternalAlert } from '../api/externalAlerts';
import { useIncidentResources, type IncidentTarget, type IncidentViewer } from '../hooks/useIncidentResources';
import { canAccessPage } from '../utils/pageAccess';
import { IncidentTimeline } from './IncidentTimeline';
import { ResourceFailure } from './ResourceFailure';
import { RecoveryVerificationPanel } from './events/RecoveryVerificationPanel';
import { AlertNotificationHistory } from './events/AlertNotificationHistory';
import { getNotificationStage } from './events/AlertWorkflow';
import { isActiveDiagnosticJob } from './events/DiagnosticJobTag';

const statuses = {
  open: '待确认', acknowledged: '已确认', in_progress: '处理中',
  resolved: '人工登记完成', closed: '人工关闭',
};
const severities = { critical: '严重', high: '高危', medium: '中危', low: '低危' };
const colors = { critical: 'red', high: 'volcano', medium: 'gold', low: 'blue' };
const analysisLabels = {
  running: '研判中', completed: '研判完成', partial: '部分完成', failed: '研判失败', cancelled: '已取消',
};
const alertTimelineLabels: Record<string, string> = {
  ingested: '告警接入', duplicate: '重复接收', reopened: '告警复发',
  source_resolved: '监控源报告恢复',
  status: '状态变更', diagnostic_queued: '诊断入队', diagnostic_finished: '诊断完成',
  incident_created: '转为故障', recovery_started: '开始恢复验证',
  recovery_observing: '恢复验证观察中', recovery_verified: '恢复检查通过',
  recovery_failed: '恢复检查失败', recovery_blocked: '恢复验证受阻',
  recovery_evaluated: '恢复验证', recovery_cancelled: '取消恢复验证',
};
const alertStatusLabels: Record<string, string> = {
  open: '待确认', acknowledged: '已确认', in_progress: '处理中',
  resolved: '人工登记完成', closed: '人工已关闭', queued: '排队中',
  running: '执行中', completed: '已完成', partial: '部分完成',
  failed: '失败', cancelled: '已取消', observing: '待观察',
  verified: '检查通过', blocked: '验证受阻',
};
const slaLabels = { on_track: '正常', at_risk: '临近', breached: '已超时', met: '已达标' };
const slaColors = { on_track: 'green', at_risk: 'gold', breached: 'red', met: 'blue' };
const ticketTransitions: Record<IncidentTicketStatus, IncidentTicketStatus[]> = {
  open: ['in_progress', 'closed'], in_progress: ['resolved', 'closed'],
  resolved: ['in_progress', 'closed'], closed: [],
};
type Sections = ReturnType<typeof useIncidentResources>;

export function IncidentDetailDrawer({ incident, currentUser, onClose }: {
  incident: IncidentTarget | null; currentUser: IncidentViewer; onClose: () => void;
}) {
  if (!incident || !canAccessPage(currentUser, 'incidents')) return null;
  return <IncidentContext key={`${incident.id}:${incident.asset_id}:${currentUser.role}`}
    incident={incident} currentUser={currentUser} onClose={onClose} />;
}

function IncidentContext({ incident, currentUser, onClose }: {
  incident: IncidentTarget; currentUser: IncidentViewer; onClose: () => void;
}) {
  const sections = useIncidentResources(incident, currentUser);
  const { detail, history, alert, refresh, refreshing, refreshVersion } = sections;
  const linked = !detail.error && !alert.error && alert.data;
  const checking = detail.refreshing || alert.refreshing;
  const canWrite = canAccessPage(currentUser, 'incidents', 'write');
  const title = sections.removed ? undefined : detail.data?.title ?? ('title' in incident ? incident.title : undefined);
  return <Drawer title={title ? `故障详情 · ${title}` : '故障详情'} open onClose={onClose} width={640}>
    <div className="detail-stack">
    <div><Button aria-label="刷新故障详情" icon={<RefreshCw size={16} />}
      loading={refreshing} onClick={refresh} /></div>
    <ResourceFailure title="故障详情" {...detail} retained={!!detail.data} />
    {detail.loading && <Skeleton active />}
    {detail.data && <>
      <BasicInfo detail={detail.data} />
      <LinkedAlert sections={sections} />
    </>}
    {!sections.removed && <IncidentTickets key={canWrite ? 'write' : 'read'} detail={detail.data ?? incident}
      sections={sections} writable={canWrite && !!detail.data && !detail.error && !detail.refreshing} />}
    {detail.data && linked && <>
        <IncidentNotifications key={linked.id} alert={linked} currentUser={currentUser} onUpdated={refresh}
          checking={checking} refreshVersion={refreshVersion} />
        <RecoveryVerificationPanel alert={linked} currentUser={currentUser} onConflict={refresh}
          checking={checking} refreshVersion={refreshVersion} />
    </>}
    {sections.showTimeline && <section className="ops-panel" aria-label="处置时间线">
      <h3>处置时间线</h3><IncidentTimeline history={history} />
    </section>}
    </div>
  </Drawer>;
}

function useTicketActions({ detail, sections, writable }: {
  detail: IncidentTarget; sections: Sections; writable: boolean;
}) {
  const { tickets, loadTickets } = sections;
  const [ticketOpen, setTicketOpen] = useState(false);
  const [ticketTarget, setTicketTarget] = useState<IncidentTicket | null>(null);
  const [ticketSubmitting, setTicketSubmitting] = useState(false);
  const [ticketMessages, ticketHolder] = message.useMessage();
  const [ticketForm] = Form.useForm<{
    title: string; description: string; priority: IncidentSeverity; due_at?: string;
  }>();
  const canSubmit = useRef(false);
  useLayoutEffect(() => {
    canSubmit.current = writable && ticketOpen && !ticketSubmitting;
    return () => { canSubmit.current = false; };
  }, [writable, ticketOpen, ticketSubmitting]);
  const submitTicket = async () => {
    if (!canSubmit.current) return;
    const values = await ticketForm.validateFields().catch(() => null);
    if (!values || !canSubmit.current) return;
    canSubmit.current = false;
    setTicketSubmitting(true);
    try {
      await createIncidentTicket(detail.id, { ...values, due_at: values.due_at ? platformDateTimeToUtc(values.due_at) : undefined });
      ticketMessages.success('工单已创建');
      setTicketOpen(false); ticketForm.resetFields();
      if (!tickets.data) loadTickets();
    } catch (error) {
      if (error instanceof ApiError && [401, 403, 404, 410].includes(error.status)) {
        setTicketOpen(false);
        void sections.detail.refresh();
      }
      ticketMessages.error(error instanceof Error ? error.message : '工单创建失败');
    }
    finally { setTicketSubmitting(false); }
  };
  const advanceTicket = async (status: IncidentTicketStatus) => {
    if (!ticketTarget || !writable || tickets.error || tickets.refreshing || ticketSubmitting
      || !ticketTransitions[ticketTarget.status].includes(status)) return;
    setTicketSubmitting(true);
    try {
      await updateIncidentTicket(ticketTarget, status, '人工更新工单');
      ticketMessages.success('工单状态已更新');
      setTicketTarget(null);
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        setTicketTarget(null);
        loadTickets();
        ticketMessages.warning('工单状态已变化，请核对最新状态后重试');
      } else ticketMessages.error(error instanceof Error ? error.message : '工单更新失败');
    }
    finally { setTicketSubmitting(false); }
  };

  return { ticketHolder, ticketOpen, setTicketOpen, ticketTarget, setTicketTarget, ticketSubmitting,
    ticketForm, submitTicket, advanceTicket };
}

function BasicInfo({ detail }: { detail: Incident }) {
  return <section className="ops-panel"><h3>基本信息</h3><div className="detail-grid">
        <span>状态</span><strong>{statuses[detail.status]}</strong>
        <span>级别</span><strong><Tag color={colors[detail.severity]}>{severities[detail.severity]}</Tag></strong>
        <span>资产</span><strong>{detail.asset_name} · {detail.asset_id}</strong>
        <span>创建人</span><strong>{detail.operator}</strong>
        <span>创建时间</span><strong>{formatPlatformDateTime(detail.created_at)}</strong>
        <span>更新时间</span><strong>{formatPlatformDateTime(detail.updated_at ?? detail.created_at)}</strong>
        <span>SLA</span><strong><Tag color={slaColors[detail.sla_status ?? 'on_track']}>{slaLabels[detail.sla_status ?? 'on_track']}</Tag>
          {detail.sla_due_at ? ` · 到期 ${formatPlatformDateTime(detail.sla_due_at)}` : null}</strong>
      </div><p>{detail.description}</p></section>;
}

function LinkedAlert({ sections }: { sections: Sections }) {
  const { detail, notice, alert: linked, alertHistory } = sections;
  const alert = linked.data;
  const alertTimeline = alertHistory.data;
  return <>
      <section className="ops-panel"><h3>关联上下文</h3>
        {notice && <Alert type="warning" showIcon message={notice} />}
        <ResourceFailure title="关联告警" {...linked} retained={!!alert} />
        {linked.loading && <Skeleton active title={false} paragraph={{ rows: 2 }} />}
        {!detail.data?.alert_id ? <p>此故障未关联外部告警，暂无关联恢复验证。</p> : null}
        {alert ? <><p><strong>告警：</strong>{alert.title} · {statuses[alert.status]}</p>
          <p><strong>接收时间：</strong>{formatPlatformDateTime(alert.received_at)}</p>
          <p><strong>诊断：</strong>{alert.latest_analysis
            ? `${analysisLabels[alert.latest_analysis.status] ?? '未知状态'} · ${alert.latest_analysis.summary}`
            : '暂无诊断结果'}</p></> : null}
      </section>
      {alert ? <section className="ops-panel" aria-label="关联告警时间线">
        <h3>关联告警时间线</h3>
        <ResourceFailure title="关联告警时间线" {...alertHistory} retained={!!alertTimeline} />
        {alertHistory.loading && <Skeleton active title={false} paragraph={{ rows: 2 }} />}
        {alertTimeline && (alertTimeline.length ? <Timeline items={alertTimeline.map((entry) => ({
          children: <div className="timeline-entry">
            <strong>{alertTimelineLabels[entry.event_type] ?? '其他事件'} · {alertStatusLabels[entry.status] ?? entry.status}</strong>
            <span>{entry.note}</span>
            <small>{entry.operator} · {formatPlatformDateTime(entry.created_at)}</small>
          </div>,
        }))} /> : <p>暂无告警时间线记录。</p>)}
      </section> : null}
  </>;
}

function IncidentTickets({ detail, sections, writable }: {
  detail: IncidentTarget; sections: Sections; writable: boolean;
}) {
  const zone = usePlatformTimezone();
  const { tickets, loadTickets } = sections;
  const { ticketHolder, ticketOpen, setTicketOpen, ticketTarget, setTicketTarget, ticketSubmitting,
    ticketForm, submitTicket, advanceTicket } = useTicketActions({ detail, sections, writable });
  return <>{ticketHolder}
      {sections.detail.data && <section className="ops-panel" aria-label="关联工单">
        <div className="panel-heading"><div><h3>关联工单</h3><span>工单状态与故障 SLA 分开记录</span></div>
          <Space><Button loading={tickets.loading || tickets.refreshing} onClick={loadTickets}>加载工单</Button>{writable ? <Button type="primary" icon={<Plus size={15} />} onClick={() => setTicketOpen(true)}>新建工单</Button> : null}</Space>
        </div>
        <ResourceFailure title="关联工单" {...tickets} retained={!!tickets.data} />
        {tickets.loading && <Skeleton active title={false} paragraph={{ rows: 2 }} />}
        {tickets.data ? <Table<IncidentTicket> rowKey="id" size="small" pagination={false} dataSource={tickets.data} locale={{ emptyText: '暂无关联工单' }} columns={[
          { title: '工单', render: (_, item) => <div className="stacked-cell"><strong>{item.title}</strong><small>{item.description}</small></div> },
          { title: '优先级', dataIndex: 'priority', render: (value: IncidentSeverity) => <Tag color={colors[value]}>{severities[value]}</Tag> },
          { title: '状态', dataIndex: 'status', render: (value: IncidentTicketStatus) => <Tag>{value === 'open' ? '待处理' : value === 'in_progress' ? '处理中' : value === 'resolved' ? '已解决' : '已关闭'}</Tag> },
          { title: 'SLA 到期', render: (_, item) => item.due_at ? <><Tag color={slaColors[item.sla_status]}>{slaLabels[item.sla_status]}</Tag><small>{formatPlatformDateTime(item.due_at)}</small></> : '—' },
          ...(writable && !tickets.error ? [{ title: '操作', width: 90, render: (_: unknown, item: IncidentTicket) => item.status !== 'closed' ? <Button type="link" onClick={() => setTicketTarget(item)}>推进</Button> : null }] : []),
        ]} /> : !tickets.loading && !tickets.error && <Alert type="info" showIcon message="工单尚未加载" />}
      </section>}
      <Modal title="新建工单" open={ticketOpen} okButtonProps={{ disabled: !writable }} confirmLoading={ticketSubmitting} okText="创建工单" onOk={() => void submitTicket()} onCancel={() => setTicketOpen(false)} destroyOnHidden>
        <ResourceFailure title="故障详情" {...sections.detail} retained={!!sections.detail.data} />
        <Form form={ticketForm} layout="vertical" initialValues={{ priority: 'severity' in detail ? detail.severity : undefined }} clearOnDestroy>
          <Form.Item name="title" label="工单标题" rules={[{ required: true, min: 3 }]}><Input maxLength={160} /></Form.Item>
          <Form.Item name="description" label="处理要求" rules={[{ required: true, min: 3 }]}><Input.TextArea rows={3} maxLength={5000} /></Form.Item>
          <Form.Item name="priority" label="优先级" rules={[{ required: true }]}><Select options={Object.entries(severities).map(([value, label]) => ({ value, label }))} /></Form.Item>
          <Form.Item name="due_at" label={`SLA 到期时间（${zone}）`}><Input type="datetime-local" /></Form.Item>
        </Form>
      </Modal>
      <Modal title="推进工单" open={ticketTarget !== null} confirmLoading={ticketSubmitting} onCancel={() => setTicketTarget(null)} footer={null} destroyOnHidden>
        {ticketTarget ? <Space direction="vertical" style={{ width: '100%' }}>
          <p><strong>{ticketTarget.title}</strong></p>
          {ticketTransitions[ticketTarget.status].map((value) => (
            <Button key={value} block disabled={!writable || !!tickets.error || tickets.refreshing || ticketSubmitting} onClick={() => void advanceTicket(value)}>
              {value === 'in_progress' ? (ticketTarget.status === 'resolved' ? '重新处理' : '开始处理')
                : value === 'resolved' ? '标记已解决' : '关闭工单'}
            </Button>
          ))}
        </Space> : null}
      </Modal>
  </>;
}

function IncidentNotifications({ alert, currentUser, onUpdated, checking, refreshVersion }: {
  alert: ExternalAlert; currentUser: IncidentViewer; onUpdated: () => void; checking: boolean; refreshVersion: number;
}) {
  const [open, setOpen] = useState(false);
  const stage = getNotificationStage(alert.notification_summary, alert.latest_analysis, isActiveDiagnosticJob(alert.latest_job));
  return <section aria-label="管理员通知"><h3>管理员通知</h3>
    <Tag color={stage.tone === 'blocked' ? 'gold' : stage.tone === 'complete' ? 'green' : 'blue'}>{stage.value}</Tag>
    <p>{stage.detail}</p>
    <Button aria-label="查看管理员通知记录" onClick={() => setOpen((value) => !value)}>
      {open ? '收起通知记录' : '查看通知记录'}
    </Button>
    {open ? <AlertNotificationHistory currentUser={currentUser} alertId={alert.id} onUpdated={onUpdated}
      checking={checking} refreshVersion={refreshVersion} /> : null}
  </section>;
}
