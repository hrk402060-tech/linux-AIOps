import { Fragment, useId, useState, type ReactNode } from 'react';
import { Button, Empty, Pagination, Spin, Tooltip } from 'antd';
import { ChevronRight } from 'lucide-react';
import type { DiagnosticGrant, DiagnosticGrantList, DiagnosticGrantStatus } from '../../api/diagnostics';
import { formatPlatformDateTime } from '../../utils/platformPreferences';

const labels: Record<DiagnosticGrantStatus, string> = {
  active: '已生效', expired: '已过期', disabled: '已撤销', asset_disabled: '资产停用',
  target_changed: '连接目标已变更', host_key_changed: '主机指纹已变更',
};
const kinds = {
  linux: 'Linux', kubernetes: 'Kubernetes', docker: 'Docker', mysql: 'MySQL', redis: 'Redis', rabbitmq: 'RabbitMQ',
};
type RowProps = {
  grant: DiagnosticGrant; catalog: DiagnosticGrantList['catalog']; clock: number; children: ReactNode;
};

function target(grant: DiagnosticGrant) {
  const { kubernetes_config: kube, docker_config: docker, rabbitmq_config: rabbit } = grant;
  if (grant.kind === 'kubernetes' && kube) {
    return { endpoint: kube.endpoint, identity: `${kube.service_account_namespace} / ${kube.service_account_name}` };
  }
  if (grant.kind === 'docker' && docker) return { endpoint: docker.endpoint, identity: docker.proxy_identity };
  const config = (grant.kind === 'mysql' ? grant.mysql_config : grant.kind === 'redis' ? grant.redis_config
    : grant.kind === 'rabbitmq' ? rabbit : grant);
  if (!config) return { endpoint: '—', identity: '—' };
  const host = config.host.includes(':') ? `[${config.host}]` : config.host;
  return { endpoint: `${grant.kind === 'rabbitmq' ? 'https://' : ''}${host}:${config.port}`, identity: config.username };
}

function Credentials({ grant }: { grant: DiagnosticGrant }) {
  const key = !grant.kind || grant.kind === 'linux';
  const secret = key ? '私钥' : grant.kind === 'kubernetes' || grant.kind === 'docker' ? 'Token' : '密码';
  return <>
    <div>
      <strong>凭据与指纹</strong>
      <div>{secret}：{grant.secret_configured ? '********' : '未配置'}</div>
      {key ? <>
        <div>密钥：<code>{grant.key_fingerprint}</code></div>
        <div>主机：<code>{grant.host_fingerprint}</code></div>
      </> : <div>CA：<code>{grant.ca_fingerprint ?? '未配置'}</code></div>}
    </div>
    <div>
      <strong>更新记录</strong>
      <div>{grant.operator} · 版本 {grant.revision}</div>
      <time dateTime={grant.updated_at}>{formatPlatformDateTime(grant.updated_at)}</time>
    </div>
  </>;
}

function GrantRow({ grant, catalog, clock, children }: RowProps) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const { endpoint, identity } = target(grant);
  const remaining = Date.parse(grant.expires_at) - clock;
  const status = grant.effective_status === 'active' && remaining <= 0 ? 'expired' : grant.effective_status;
  const soon = status === 'active' && grant.kind === 'kubernetes' && remaining <= 6 * 3_600_000;
  const tone = soon ? 'warning' : status === 'active' ? 'valid' : status === 'disabled' ? 'inactive' : 'invalid';
  return <li className="grant-row">
    <div className="grant-target">
      <Tooltip title={open ? '收起授权详情' : '查看授权详情'}>
        <Button type="text" aria-label={`${open ? '收起' : '查看'} ${grant.asset_name} 授权详情`}
          aria-expanded={open} aria-controls={id} icon={<ChevronRight size={17} />} onClick={() => setOpen(!open)} />
      </Tooltip>
      <div>
        <div className="grant-name"><strong>{grant.asset_name}</strong><span>{kinds[grant.kind ?? 'linux']}</span></div>
        <div className="grant-meta">{endpoint}</div>
      </div>
    </div>
    <div className="grant-validity">
      <span className={`grant-status is-${tone}`}>{soon ? '即将到期' : labels[status]}</span>
      <time className="grant-meta" dateTime={grant.expires_at}>{formatPlatformDateTime(grant.expires_at)}</time>
    </div>
    <div className="grant-scope">
      <div>{grant.action_ids.map((action, index) => <Fragment key={action}>
        {index > 0 && '、'}<span>{catalog.find(({ id }) => id === action)?.label ?? action}</span>
      </Fragment>)}</div>
      {!!grant.kubernetes_config?.namespaces.length && <div className="grant-meta">命名空间：{grant.kubernetes_config.namespaces.join('、')}</div>}
      {!!grant.kubernetes_config?.node_names?.length && <div className="grant-meta">节点：{grant.kubernetes_config.node_names.join('、')}</div>}
      {grant.rabbitmq_config && <div className="grant-meta">vhost：{grant.rabbitmq_config.vhost}</div>}
      <div className="grant-meta"><span>身份：</span><span>{identity || '—'}</span></div>
    </div>
    <div className="grant-actions">{children}</div>
    <div className="grant-details" hidden={!open} id={id}><Credentials grant={grant} /></div>
  </li>;
}

type Props = {
  data: DiagnosticGrantList; page: number; onPage: (page: number) => void; busy: boolean; clock: number;
  authoritative: boolean; loading: boolean; renewalDue: boolean; actions: (grant: DiagnosticGrant) => ReactNode;
};

export function DiagnosticGrantListView({ data, page, onPage, busy, clock, authoritative, loading, renewalDue, actions }: Props) {
  return <Spin spinning={loading}>
    <div className="grant-list" aria-busy={loading}>
      <div className="grant-columns">
        <span>服务器 / 类型</span><span>状态 / 有效期</span><span>采集范围与身份</span><span>操作</span>
      </div>
      {data.items.length ? <ul aria-label="授权列表">
        {data.items.map((grant) => <GrantRow key={grant.asset_id} grant={grant} clock={clock} catalog={data.catalog}>
          {actions(grant)}
        </GrantRow>)}
      </ul> : !loading && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
        description={!authoritative ? '授权列表加载失败' : renewalDue ? '暂无待续期的 Kubernetes 授权' : '暂无只读诊断授权'} />}
    </div>
    <Pagination hideOnSinglePage current={page} total={data.total} pageSize={50} showSizeChanger={false}
      disabled={busy} onChange={onPage} />
  </Spin>;
}
