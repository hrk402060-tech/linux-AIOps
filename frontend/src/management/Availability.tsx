import { Descriptions, Tag } from 'antd';
import { useResource } from '../hooks/useResource';
import { usePlatformTimezone } from '../utils/platformPreferences';
import { Panel, date } from './Panel';
import { read } from './request';

interface Snapshot {
  checked_at: string;
  database: {
    writable: boolean; in_recovery: boolean; synchronous_standbys: number | null;
    streaming_standbys: number | null; synchronous_commit: string | null;
  };
  replica: { id: string; api_healthy: boolean };
  evidence: 'database' | 'limited';
}

const load = read<Snapshot>('system/availability');
const restricted = '当前权限无法核验';

async function readAvailability(signal: AbortSignal): Promise<Snapshot | null> {
  let data: Snapshot;
  try {
    data = await load(signal);
  } catch (error) {
    if (error instanceof Error && 'status' in error && error.status === 404) return null;
    throw error;
  }
  const { database: db, replica, checked_at, evidence } = data;
  if (!db || !replica || typeof checked_at !== 'string' || !Number.isFinite(Date.parse(checked_at))
      || !['database', 'limited'].includes(evidence)
      || typeof replica.id !== 'string' || !/^[\w-]{1,32}$/.test(replica.id)
      || typeof replica.api_healthy !== 'boolean' || typeof db.writable !== 'boolean' || typeof db.in_recovery !== 'boolean'
      || ![db.synchronous_standbys, db.streaming_standbys].every(n => n === null || (Number.isSafeInteger(n) && n >= 0))
      || !(db.synchronous_commit === null || (typeof db.synchronous_commit === 'string' && /^[a-z_]{1,32}$/.test(db.synchronous_commit)))) {
    throw new Error('高可用状态数据不完整，请刷新后重试');
  }
  return data;
}

function Details({ snapshot }: { snapshot: Snapshot }) {
  const { database, replica, checked_at } = snapshot;
  const timezone = usePlatformTimezone();
  return <Descriptions column={{ xs: 1, sm: 1, md: 2, lg: 2, xl: 2, xxl: 2 }} bordered size="small">
    <Descriptions.Item label="当前响应副本">{replica.id}</Descriptions.Item>
    <Descriptions.Item label="当前副本 API">
      <Tag color={replica.api_healthy ? 'green' : 'orange'}>{replica.api_healthy ? '正常' : '异常'}</Tag>
    </Descriptions.Item>
    <Descriptions.Item label="数据库写入">{database.writable ? '可写' : '不可写'}</Descriptions.Item>
    <Descriptions.Item label="数据库恢复状态">{database.in_recovery ? '恢复中' : '未处于恢复模式'}</Descriptions.Item>
    <Descriptions.Item label="同步备库数">{database.synchronous_standbys ?? restricted}</Descriptions.Item>
    <Descriptions.Item label="流复制备库数">{database.streaming_standbys ?? restricted}</Descriptions.Item>
    <Descriptions.Item label="同步提交模式">{database.synchronous_commit ?? restricted}</Descriptions.Item>
    <Descriptions.Item label="检查时间"><time dateTime={checked_at} title={timezone}>{date(checked_at)}</time></Descriptions.Item>
  </Descriptions>;
}

export function Availability() {
  // A 403 clears this admin-only domain without evicting ordinary status or settings.
  const query = useResource(['management-availability'], readAvailability, {
    pollMs: data => data === null ? 0 : 30_000, maxAgeMs: 60_000, cancelOnUnmount: true,
  });
  if (query.data === null) return null;
  return <section aria-label="高可用状态" style={{ marginTop: 24 }}>
    <Panel title="高可用状态" query={query}>
      {query.data && <Details snapshot={query.data} />}
    </Panel>
  </section>;
}
