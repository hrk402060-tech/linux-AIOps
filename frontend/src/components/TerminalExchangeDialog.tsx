import { useEffect, useRef, useState, type MutableRefObject } from 'react';
import { Alert, Button, Input, Modal, Progress, Space, Table, Typography } from 'antd';
import { ArrowDownToLine, ArrowUpFromLine, File, Pause, RefreshCw, X } from 'lucide-react';
import { useResource } from '../hooks/useResource';
import { resourceGeneration } from '../hooks/resourceStore';
import { saveLocal } from './terminalCapture';
import { maxBytes, receiveFile, sendFile, validName, type Chunk, type DirectoryEntry, type PartialFile } from './terminalExchange';

type Props = { run: Chunk; sessionId: string; memory: MutableRefObject<PartialFile | null>; close: () => void };
type Meter = { phase: string; offset: number; size: number };
const sizeOf = (n: number) => n > 1048576 ? `${(n / 1048576).toFixed(1)} MiB` : `${n.toLocaleString()} 字节`;

function Directory({ run, sessionId, select }: Pick<Props, 'run' | 'sessionId'> & { select: (name: string) => void }) {
  const [page, setPage] = useState(1);
  const list = useResource(['terminal', 'exchange', sessionId, page], async signal => {
    const { total, entries } = await run({ action: 'list', page });
    signal.throwIfAborted();
    if (!Array.isArray(entries) || entries.length > 20 || entries.some(row => !validName(row.name)
      || !Number.isInteger(row.size) || row.size < 0 || row.size > maxBytes)
      || !Number.isInteger(total) || total === undefined || total < 0 || total > 4096) throw new Error('目录响应无效');
    return { entries, total };
  }, { volatile: true, staleMs: 0, maxAgeMs: 60_000 });
  return <>
    <Space><strong>授权目录</strong><Button size="small" aria-label="刷新目录" icon={<RefreshCw size={14} />}
      loading={list.loading || list.refreshing} onClick={() => void list.refresh()} /></Space>
    {list.error && <Alert type="warning" showIcon message={list.error.message} />}
    {(list.data || list.loading) && <Table<DirectoryEntry> rowKey="name" size="small" tableLayout="fixed"
      loading={list.loading} dataSource={list.data?.entries} scroll={{ y: 200 }} locale={{ emptyText: '没有可传输的文件' }}
      pagination={{ current: page, pageSize: 20, total: list.data?.total, onChange: setPage, simple: true,
        showSizeChanger: false, hideOnSinglePage: page === 1 }} columns={[
        { title: '文件名', render: (_, row) => <button type="button" disabled={!!list.error}
          style={{ border: 0, padding: 0, background: 'none', color: '#1668dc', cursor: 'pointer',
            textAlign: 'start', overflowWrap: 'anywhere' }} onClick={() => select(row.name)}>
          <File size={14} /> {row.name}</button> },
        { title: '大小', width: 115, render: (_, row) => sizeOf(row.size) },
      ]} />}
  </>;
}

export function TerminalExchange({ run, memory, sessionId, close }: Props) {
  const [local, setLocal] = useState<File | null>(null);
  const [name, setName] = useState(memory.current?.name ?? '');
  const [meter, setMeter] = useState<Meter>();
  const [error, setError] = useState('');
  const [digest, setDigest] = useState('');
  const [partial, setPartial] = useState(memory.current);
  const [busy, setBusy] = useState(false);
  const [stopping, setStopping] = useState(false);
  const pending = useRef<AbortController>();
  const field = useRef<HTMLInputElement>(null);
  const alive = useRef(true);
  const result = useRef<HTMLDivElement>(null);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; pending.current?.abort(); };
  }, []);
  useEffect(() => { if (!busy && (error || digest)) result.current?.focus(); }, [busy, error, digest]);
  function choose(value: string, file: File | null) {
    if (!file && field.current) field.current.value = '';
    setLocal(file); setName(value); setError(''); setDigest(''); setMeter(undefined);
  }
  async function start(upload: boolean) {
    if (pending.current || !validName(name) || (upload && !local)) return;
    const controller = new AbortController();
    const scope = resourceGeneration();
    const active = () => alive.current && scope === resourceGeneration();
    const check = () => { if (!active() || controller.signal.aborted) throw new Error('已暂停，请核对断点后继续'); };
    const next: Chunk = async frame => { check(); const reply = await run(frame); check(); return reply; };
    const progress = (phase: string, offset: number, size: number) => { check(); setMeter({ phase, offset, size }); };
    pending.current = controller;
    setBusy(true); setStopping(false); setError(''); setDigest('');
    try {
      if (upload && local) {
        const checksum = await sendFile(next, local, name, progress);
        check(); setDigest(`远端文件已核实 · ${checksum}`);
      } else {
        const saved = await receiveFile(next, name, memory, progress);
        check(); saveLocal(saved.blob, name);
        memory.current = null;
        setDigest(`下载内容已核实 · ${saved.digest}`);
      }
    } catch (e) {
      if (active()) setError(e instanceof Error ? e.message : '传输中断，请重新核对');
    } finally {
      pending.current = undefined;
      if (active()) { setBusy(false); setStopping(false); setPartial(memory.current); }
    }
  }
  const invalid = !validName(name);
  const large = !!local && local.size > maxBytes;
  return <Modal open title="文件传输" width={650} footer={null} onCancel={close} closable={!busy}
    keyboard={!busy} maskClosable={false}>
    <section style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 12, overflowWrap: 'anywhere' }}>
      {!busy && <Directory run={run} sessionId={sessionId} select={value => choose(value, null)} />}
      <Typography.Text type="secondary">单文件上限 128 MiB · 不覆盖已有文件</Typography.Text>
      <input type="file" aria-label="选择上传文件" ref={field} disabled={busy}
        onChange={e => { const file = e.target.files?.[0]; choose(file?.name ?? '', file ?? null); }} />
      <Input aria-label="远端文件名" placeholder="远端文件名" value={name} disabled={busy}
        onChange={event => choose(event.target.value, local)} />
      {name && invalid && <span role="alert">仅限中英文、数字、下划线、短横线和点，不含目录或隐藏文件。</span>}
      {large && <span role="alert">所选文件超过 128 MiB</span>}
      {partial && !busy && <Space wrap>
        <Button icon={<ArrowDownToLine size={15} />} onClick={() => choose(partial.name, null)}>选择下载断点</Button>
        <span>{partial.name} · 已接收 {sizeOf(partial.parts.reduce((sum, p) => sum + p.length, 0))}</span>
        <Button size="small" icon={<X size={14} />} onClick={() => {
          memory.current = null; setPartial(null); setError('');
        }}>清除本地断点</Button>
      </Space>}
      <Space wrap>
        <Button type="primary" icon={<ArrowUpFromLine size={15} />} disabled={busy || invalid || large || !local}
          onClick={() => void start(true)}>上传或续传</Button>
        <Button icon={<ArrowDownToLine size={15} />} disabled={busy || invalid || !!partial && partial.name !== name}
          onClick={() => void start(false)}>{partial ? '继续下载' : '下载文件'}</Button>
        {busy && <Button icon={<Pause size={15} />} disabled={stopping} onClick={() => {
          pending.current?.abort(); setStopping(true);
        }}>{stopping ? '正在暂停' : '暂停'}</Button>}
      </Space>
      {busy && meter && <div role="status">
        {meter.phase} · {sizeOf(meter.offset)} / {sizeOf(meter.size)}
        <Progress percent={meter.size ? Math.floor(100 * meter.offset / meter.size) : 0} />
      </div>}
      {(error || digest) && <div tabIndex={-1} ref={result}>
        <Alert type={error ? 'warning' : 'success'} showIcon message={error || `${name} · SHA-256`} description={digest || undefined} />
      </div>}
    </section>
  </Modal>;
}
