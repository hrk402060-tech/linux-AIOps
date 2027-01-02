import { useEffect, useRef, type MutableRefObject } from 'react';
import { FitAddon } from '@xterm/addon-fit';
import { Terminal } from '@xterm/xterm';
import '@xterm/xterm/css/xterm.css';

import type { Asset } from '../types/asset';
import type { TerminalConnectionDetails, TerminalTicket } from '../types/terminal';
import type { Transfer } from './TerminalTools';
import type { BlockResult, Chunk } from './terminalExchange';

type ConnectionState = 'connected' | 'closed' | 'failed';
type StateListener = (state: ConnectionState, details?: TerminalConnectionDetails) => void;
interface TerminalMessage extends TerminalConnectionDetails {
  type: string; data?: string; code?: string; id?: string; size?: number; result?: BlockResult; blocks?: boolean;
}
interface TerminalEvents { onStateChange: StateListener; onOutput?: (value: string) => void; }

const endMessages: Record<string, string> = {
  closed: '会话已关闭', terminated: '会话已由用户断开', timeout: '会话已超时',
  failed: 'SSH 连接失败', revoked: '登录已失效，会话已断开',
};

function readTerminalMessage(data: unknown): TerminalMessage | null {
  try {
    const value: unknown = typeof data === 'string' ? JSON.parse(data) : null;
    if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
    const record = value as Record<string, unknown>;
    if (typeof record.type !== 'string') return null;
    for (const key of ['data', 'message', 'reason', 'ended_at', 'code']) {
      if (record[key] != null && typeof record[key] !== 'string') return null;
    }
    return record as unknown as TerminalMessage;
  } catch { return null; }
}

function handleTerminalMessage(
  message: TerminalMessage, terminal: Terminal, events: TerminalEvents,
  finish: (state: 'closed' | 'failed', details: TerminalConnectionDetails) => void,
  resize: () => void,
) {
  if (message.type === 'error' && message.code === 'ai_execution_disabled') {
    terminal.writeln(message.message ?? 'AI 仅提供只读建议，不执行终端命令');
    return;
  }
  if (message.type === 'connected') {
    terminal.clear();
    events.onStateChange('connected', { files: message.files === true, via_jump: message.via_jump === true });
    resize();
  } else if (message.type === 'closed' || message.type === 'error') {
    finish(message.type === 'closed' ? 'closed' : 'failed', {
      reason: message.reason ?? (message.type === 'closed' ? 'closed' : 'failed'),
      message: message.message, ended_at: message.ended_at,
    });
  } else if (message.type === 'output') {
    terminal.write(message.data ?? ''); events.onOutput?.(message.data ?? '');
  }
}

function bindTerminalSocket(socket: WebSocket, terminal: Terminal, ticket: TerminalTicket, events: TerminalEvents) {
  let disposed = false;
  let finished = false;
  let seq = 0;
  let pending: { id: string; resolve: (v: { size: number; data: string }) => void; reject: (e: Error) => void; timer: number } | null = null;
  let block: { id: string; resolve: (v: BlockResult) => void; reject: (e: Error) => void; timer: number } | null = null;
  function failTransfer(reason: string) {
    if (block) { clearTimeout(block.timer); block.reject(new Error(reason)); block = null; }
    if (!pending) return;
    clearTimeout(pending.timer); pending.reject(new Error(reason)); pending = null;
  }
  const transfer: Transfer = (name, data) => new Promise((resolve, reject) => {
    if (pending || block || disposed || finished || socket.readyState !== WebSocket.OPEN) {
      reject(new Error('会话未就绪或文件正在传输')); return;
    }
    const id = String(++seq);
    const timer = window.setTimeout(() => failTransfer('传输超时，结果未知，请核对远端文件'), 30000);
    pending = { id, timer, resolve, reject };
    try { socket.send(JSON.stringify({ type: 'file', direction: data == null ? 'download' : 'upload', id, name, data })); }
    catch { failTransfer('文件请求未发出'); }
  });
  const chunk: Chunk = frame => new Promise((resolve, reject) => {
    if (pending || block || disposed || finished || socket.readyState !== WebSocket.OPEN) {
      reject(new Error('会话未就绪或文件正在传输')); return;
    }
    const id = String(++seq);
    const timer = window.setTimeout(() => failTransfer('传输超时，请核对远端断点'), 45000);
    block = { id, timer, resolve, reject };
    try { socket.send(JSON.stringify({ ...frame, type: 'file', direction: 'blocks', id })); }
    catch { failTransfer('文件分块请求未发出'); }
  });
  const send = (payload: object) => {
    if (!disposed && !finished && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(payload));
  };
  const resize = () => send({ type: 'resize', columns: terminal.cols, rows: terminal.rows });
  const finish = (state: 'closed' | 'failed', details: TerminalConnectionDetails) => {
    if (disposed || finished) return;
    finished = true;
    failTransfer('连接中断，传输结果未确认');
    const message = details.message || endMessages[details.reason ?? ''] || '会话已断开';
    terminal.writeln(''); terminal.writeln(message);
    events.onStateChange(state, { ...details, message });
    socket.close(1000);
  };
  const transportError = () => finish('failed', {
    reason: 'transport_error', message: '终端连接已中断，请重新连接',
  });
  socket.addEventListener('open', () => {
    if (disposed || finished) { socket.close(1000); return; }
    send({ type: 'auth', ticket: ticket.ticket, columns: terminal.cols, rows: terminal.rows });
  });
  socket.addEventListener('message', (event) => {
    if (disposed || finished) return;
    const message = readTerminalMessage(event.data);
    if (!message) {
      finish('failed', { reason: 'protocol_error', message: '终端响应异常，请重新连接' });
      return;
    }
    if (message.type === 'connected' && message.files === true && message.blocks === true) transfer.block = chunk;
    if (message.type === 'file_block' || (message.type === 'file_error' && block)) {
      if (!block || block.id !== message.id) return;
      if (message.type === 'file_error') failTransfer(message.message || '分块传输失败');
      else if (message.result && typeof message.result === 'object' && !Array.isArray(message.result)) {
        clearTimeout(block.timer); block.resolve(message.result); block = null;
      } else failTransfer('无效的文件响应');
      return;
    }
    if (message.type === 'file_done' || message.type === 'file_error') {
      if (!pending || pending.id !== message.id) return;
      if (message.type === 'file_error') failTransfer(message.message || '传输失败');
      else if (typeof message.data === 'string' && message.data.length <= 699052 &&
        typeof message.size === 'number' && Number.isInteger(message.size) && message.size >= 0 && message.size <= 524288) {
        clearTimeout(pending.timer); pending.resolve({ data: message.data, size: message.size }); pending = null;
      } else failTransfer('无效的文件响应');
      return;
    }
    handleTerminalMessage(message, terminal, events, finish, resize);
  });
  socket.addEventListener('error', transportError);
  socket.addEventListener('close', (event) => {
    if (event.code === 1000) finish('closed', { reason: 'closed' });
    else transportError();
  });
  return {
    resize, transfer, input: (data: string) => send({ type: 'input', data }),
    dispose: () => { disposed = true; failTransfer('终端已关闭'); socket.close(1000); },
  };
}

export function TerminalConsole({ asset, ticket, onStateChange, onOutput, transfer }: {
  asset: Asset; ticket: TerminalTicket; onStateChange: StateListener;
  onOutput?: (value: string) => void;
  transfer?: MutableRefObject<Transfer | null>;
}) {
  const container = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!container.current) return;
    const terminal = new Terminal({
      cursorBlink: true, convertEol: true, fontSize: 14, scrollback: 5000,
      fontFamily: 'ui-monospace, SFMono-Regular, Consolas, monospace',
      theme: { background: '#101713', foreground: '#d7e5dc', cursor: '#75d3aa' },
    });
    const fit = new FitAddon();
    terminal.loadAddon(fit);
    let live = true;
    const host = container.current;
    // Opening schedules an xterm viewport frame; skip a discarded StrictMode mount.
    queueMicrotask(() => {
      if (!live) return;
      terminal.open(host); fit.fit();
      terminal.writeln('正在建立加密 SSH 会话...');
    });
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const socket = new WebSocket(protocol + '//' + window.location.host + ticket.websocket_path);
    const connection = bindTerminalSocket(socket, terminal, ticket, { onStateChange, onOutput });
    if (transfer) transfer.current = connection.transfer;
    const input = terminal.onData((data) => {
      connection.input(data);
    });
    const observer = new ResizeObserver(() => {
      fit.fit();
      connection.resize();
    });
    observer.observe(container.current);
    return () => {
      live = false;
      if (transfer) transfer.current = null;
      connection.dispose(); observer.disconnect(); input.dispose(); terminal.dispose();
    };
  }, [asset.id, ticket, onOutput, onStateChange, transfer]);
  return <div className="terminal-console" ref={container} aria-label={asset.name + ' SSH 终端'} />;
}
