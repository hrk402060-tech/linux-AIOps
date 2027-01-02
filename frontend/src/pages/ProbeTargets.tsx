import { Checkbox, Form, Input, Radio, Select, Space, Tag } from 'antd';
import type { EndpointResult, ProbeTargetsSpec } from '../api/probes';
import type { CmdbServiceAsset } from '../types/cmdb';

type Hosts = { assets: CmdbServiceAsset[]; primary?: string };
type Props = Hosts & { value?: ProbeTargetsSpec; onChange?: (next: ProbeTargetsSpec | undefined) => void };

function Selector({ assets, primary, value, onChange }: Props) {
  return <Space direction="vertical" style={{ width: '100%' }}>
    <Radio.Group value={value?.kind ?? 'single'} onChange={event => {
      const kind = event.target.value;
      if (kind === 'members') onChange?.({ kind, asset_ids: [] });
      else if (kind === 'vip') onChange?.({ kind, addresses: [], approved: false });
      else onChange?.(undefined);
    }}>
      <Radio value="single">单服务器</Radio>
      <Radio value="members">多服务器域名</Radio>
      <Radio value="vip">负载均衡 VIP</Radio>
    </Radio.Group>
    {value?.kind === 'members' && <Select mode="multiple" maxCount={3} style={{ width: '100%' }}
      aria-label="其他承载服务器" placeholder="其他承载服务器（1 至 3 台）" disabled={!primary}
      value={value.asset_ids} options={assets.filter(item => item.status === 'active' && item.asset_id !== primary)
        .map(item => ({ value: item.asset_id, label: `${item.asset_name} · ${item.asset_host}` }))}
      onChange={ids => onChange?.({ kind: 'members', asset_ids: ids })} />}
    {value?.kind === 'vip' && <>
      <Input.TextArea aria-label="负载均衡地址" value={value.addresses.join('\n')}
        onChange={e => onChange?.({ kind: 'vip', addresses: e.target.value.split('\n'), approved: false })}
        rows={3} maxLength={184} placeholder="负载均衡地址，每行一个 IP，最多 4 个" />
      <Checkbox checked={value.approved}
        onChange={e => onChange?.({ ...value, approved: e.target.checked })}>批准上述地址用于本服务健康检查</Checkbox>
    </>}
  </Space>;
}

function error(value?: ProbeTargetsSpec): string | null {
  if (value?.kind === 'members' && !value.asset_ids.length) return '请至少再选择一台承载服务器';
  if (value?.kind !== 'vip') return null;
  if (!value.addresses.length || value.addresses.length > 4 || value.addresses.some(item => !item.trim())) {
    return '请输入 1 至 4 个 IP，每行一个';
  }
  return value.approved ? null : '请确认批准上述地址';
}

export function ProbeTargets(props: Hosts) {
  return <Form.Item label="拨测方式" name="targets" validateTrigger="onSubmit" rules={[{
    validator: async (_, value?: ProbeTargetsSpec) => {
      const problem = error(value);
      if (problem) throw new Error(problem);
    },
  }]}><Selector {...props} /></Form.Item>;
}

export function EndpointResults({ items }: { items?: EndpointResult[] }) {
  return items?.map(item => <div key={item.address} style={{ overflowWrap: 'anywhere' }}>
    <strong>{item.address}</strong>{' '}
    <Tag color={item.status === 'healthy' ? 'green' : 'red'}>{item.http_status ?? '连接失败'}</Tag>
    {item.latency_ms !== null && <span>{item.latency_ms} ms</span>}
  </div>);
}
