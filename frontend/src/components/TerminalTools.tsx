import { useEffect, useRef, useState, type MutableRefObject } from 'react';
import { Alert, Button, Input, Modal, Space, Tag, Tooltip } from 'antd';
import { ArrowDownToLine, ArrowUpFromLine, CircleStop, FileUp, FolderSync, Pause, Play, Trash2, Videotape } from 'lucide-react';
import { buildCapture, durationLimit, maxImport, readCapture, saveLocal, type Capture } from './terminalCapture';
import type { Chunk, PartialFile } from './terminalExchange';
import { TerminalExchange } from './TerminalExchangeDialog';

export type Transfer = ((name: string, data?: string) => Promise<{ size: number; data: string }>) & { block?: Chunk };
interface Props {
  connected: boolean; viaJump: boolean; files: boolean;
  transfer: MutableRefObject<Transfer | null>;
  output: MutableRefObject<((text: string) => void) | null>;
  download?: MutableRefObject<PartialFile | null>;
  sessionId?: string;
}

function Replay({ capture }: { capture: Capture }) {
  const [elapsed, setElapsed] = useState(-1);
  const [playing, setPlaying] = useState(false);
  const end = capture.frames.at(-1)?.[0] ?? 0;
  const console = useRef<HTMLPreElement>(null);
  const playFrom = useRef(0);
  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(() => {
      const ms = performance.now() - playFrom.current;
      setElapsed(Math.min(ms, end));
      if (ms >= end) setPlaying(false);
    }, 100);
    return () => window.clearInterval(timer);
  }, [end, playing]);
  useEffect(() => {
    if (console.current) console.current.scrollTop = console.current.scrollHeight;
  }, [elapsed]);
  return <>
    <pre ref={console} aria-label="录像输出" style={{ height: 240, overflow: 'auto', color: '#d7e5dc', background: '#101713', padding: 12, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
      {capture.frames.filter(([ms]) => ms <= elapsed).map(([, text]) => text).join('')}
    </pre>
    <Space>
      <Button icon={playing ? <Pause size={15} /> : <Play size={15} />} onClick={() => {
        const from = elapsed >= end ? 0 : Math.max(0, elapsed);
        playFrom.current = performance.now() - from;
        setElapsed(from); setPlaying(!playing && end > 0);
      }}>{playing ? '暂停' : '播放'}</Button>
      <input type="range" aria-label="录像进度" min={0} max={end} value={Math.max(0, elapsed)} onChange={e => {
        setPlaying(false); setElapsed(Number(e.target.value));
      }} />
      <span>{(Math.max(0, elapsed) / 1000).toFixed(1)} / {(end / 1000).toFixed(1)} 秒</span>
    </Space>
  </>;
}

function Files({ transfer, close }: Pick<Props, 'transfer'> & { close: () => void }) {
  const [name, setName] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [status, setStatus] = useState<{ error: boolean; text: string }>();
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  const result = useRef<HTMLDivElement>(null);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  useEffect(() => { if (status && !busy) result.current?.focus(); }, [status, busy]);
  const valid = /^[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_.\u4e00-\u9fff-]{0,127}$/u.test(name)
    && new TextEncoder().encode(name).length <= 240;
  async function send(upload: boolean) {
    const current = transfer.current;
    if (busy || !valid || !current || (upload && !file)) return;
    setBusy(true); setStatus(undefined);
    try {
      let body: string | undefined;
      if (upload && file) {
        if (file.size > 524288) throw new Error('文件超过 512 KiB');
        const bytes = new Uint8Array(await file.arrayBuffer());
        let binary = '';
        for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
        body = btoa(binary);
      }
      if (!live.current || current !== transfer.current) return;
      const reply = await current(name, body);
      if (!live.current || current !== transfer.current) return;
      if (upload && reply.size !== file?.size) throw new Error('上传结果未确认，请核对远端文件');
      if (!upload) {
        const bytes = Uint8Array.from(atob(reply.data), c => c.charCodeAt(0));
        if (bytes.length !== reply.size) throw new Error('文件大小不匹配');
        saveLocal(new Blob([bytes], { type: 'application/octet-stream' }), name);
      }
      setStatus({ error: false, text: `${upload ? '已上传' : '已接收'} ${name} · ${reply.size} 字节` });
    } catch (error) {
      if (live.current) setStatus({ error: true, text: error instanceof Error ? error.message : '文件传输失败' });
    } finally { if (live.current) setBusy(false); }
  }
  return <Modal open title="文件传输" footer={null} onCancel={close} closable={!busy} keyboard={!busy} maskClosable={!busy}>
    <Space direction="vertical" style={{ width: '100%' }} size="middle">
      <div>仅限授权目录内的普通文件，单个文件不超过 512 KiB，不覆盖已有文件。</div>
      <input type="file" aria-label="选择上传文件" disabled={busy} style={{ maxWidth: '100%' }} onChange={e => {
        const next = e.target.files?.[0]; setFile(next ?? null); setName(next?.name ?? ''); setStatus(undefined);
      }} />
      <Input aria-label="远端文件名" placeholder="远端文件名" value={name} disabled={busy} onChange={e => {
        setName(e.target.value); setStatus(undefined);
      }} />
      {name && !valid && <div role="alert">仅限中英文、数字、下划线、短横线和点，不含路径，不以点或短横线开头。</div>}
      <Space wrap>
        <Button type="primary" icon={<ArrowUpFromLine size={16} />} disabled={!valid || !file || busy} onClick={() => void send(true)}>上传文件</Button>
        <Button icon={<ArrowDownToLine size={16} />} disabled={!valid || busy} onClick={() => void send(false)}>下载文件</Button>
        {busy && <span role="status">传输中</span>}
      </Space>
      {status && <div ref={result} tabIndex={-1}><Alert type={status.error ? 'error' : 'success'} message={status.text} /></div>}
    </Space>
  </Modal>;
}

export function TerminalTools({ connected, viaJump, files, transfer, output, download, sessionId }: Props) {
  const [panel, setPanel] = useState<'files' | 'record' | null>(null);
  const [recording, setRecording] = useState(false);
  const [capture, setCapture] = useState<Capture | null>(null);
  const [error, setError] = useState('');
  const generation = useRef(0);
  const buffer = useRef<ReturnType<typeof buildCapture> | null>(null);
  const timer = useRef<number | undefined>(undefined);
  function stop() {
    output.current = null; clearTimeout(timer.current); setRecording(false);
    if (buffer.current?.frames.length) setCapture(buffer.current);
    else setError('没有录到终端输出');
    buffer.current = null;
  }
  function start() {
    if (!connected) return;
    const begin = performance.now();
    const data = buildCapture();
    buffer.current = data; setError(''); setRecording(true); setPanel(null);
    const end = () => { stop(); setError('录像已达时长或容量上限'); setPanel('record'); };
    timer.current = window.setTimeout(end, durationLimit);
    output.current = text => { if (!data.add(text, Math.floor(performance.now() - begin))) end(); };
  }
  useEffect(() => {
    if (!connected) {
      if (buffer.current) stop();
      setPanel(current => current === 'files' ? null : current);
    }
  }, [connected]);
  useEffect(() => () => {
    output.current = null; clearTimeout(timer.current); generation.current += 1;
  }, [output]);
  async function load(file: File) {
    const current = ++generation.current;
    setError('');
    try {
      if (file.size > maxImport) throw new Error('录像超过容量上限');
      const imported = readCapture(await file.text());
      if (generation.current === current) setCapture(imported);
    } catch {
      if (generation.current === current) setError('无法读取此录像，请选择本平台导出的有效 JSON 文件');
    }
  }
  const label = recording ? '停止录制' : '本地录像';
  return <>
    {connected && viaJump && <Tag color="blue">经跳板</Tag>}
    {connected && files && <Tooltip title="文件传输"><Button aria-label="文件传输" type="text"
      icon={<FolderSync size={17} />} onClick={() => setPanel('files')} /></Tooltip>}
    <Tooltip title={label}><Button danger={recording} aria-label={label} type={recording ? 'primary' : 'text'}
      icon={recording ? <CircleStop size={17} /> : <Videotape size={17} />} onClick={() => {
        if (recording) stop(); setPanel('record');
      }}>{recording ? '录制中' : undefined}</Button></Tooltip>
    {connected && files && panel === 'files' && (transfer.current?.block && download && sessionId
      ? <TerminalExchange run={transfer.current.block} memory={download} sessionId={sessionId} close={() => setPanel(null)} />
      : <Files transfer={transfer} close={() => setPanel(null)} />)}
    <Modal open={panel === 'record'} width={660} title="本地录像" footer={null} destroyOnHidden
      onCancel={() => { generation.current += 1; setPanel(null); }}>
      <Alert type="warning" showIcon message="仅录制终端输出，不采集键盘输入。屏幕回显仍可能含敏感信息。"
        description="纯文本录像仅保存在此页面，最长 1 小时、1 MiB 或 10000 帧。换机、重连或离开前请导出并妥善保管。" />
      {error && <p role="alert">{error}</p>}
      {capture && panel === 'record' && <Replay capture={capture} />}
      <Space wrap style={{ marginTop: 16 }}>
        {!capture && connected && <Button type="primary" icon={<Videotape size={16} />} onClick={start}>确认开始录制</Button>}
        {!capture && <label style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}><FileUp size={16} />导入录像
          <input style={{ maxWidth: '100%' }} aria-label="导入录像" type="file" accept="application/json,.json" onChange={e => {
            const file = e.target.files?.[0]; if (file) void load(file); e.target.value = '';
          }} /></label>}
        {capture && <Button icon={<ArrowDownToLine size={16} />} onClick={() => saveLocal(
          new Blob([JSON.stringify(capture)], { type: 'application/json' }), `terminal-${Date.now()}.json`,
        )}>导出录像</Button>}
        {capture && <Button danger icon={<Trash2 size={16} />} onClick={() => { setCapture(null); setError(''); }}>清空录像</Button>}
      </Space>
    </Modal>
  </>;
}
