export const maxBytes = 128 * 1024 * 1024;
const block = 512 * 1024;
const hex = /^[a-f0-9]{64}$/;
interface Frame {
  action: 'list' | 'hash' | 'stat' | 'get' | 'status' | 'put' | 'commit';
  name?: string; offset?: number; size?: number; data?: string; digest?: string; stamp?: string; page?: number;
}
export interface DirectoryEntry { name: string; size: number }
export interface BlockResult {
  offset?: number; size?: number; data?: string; digest?: string; stamp?: string; complete?: boolean;
  entries?: DirectoryEntry[]; total?: number;
}
export type Chunk = (frame: Frame) => Promise<BlockResult>;
export type PartialFile = { name: string; size: number; digest: string; stamp: string; parts: Uint8Array<ArrayBuffer>[] };
type Progress = (phase: string, offset: number, size: number) => void;
type Memory = { current: PartialFile | null };

function check(value: unknown, reason = '文件响应不完整，请重新核对'): asserts value {
  if (!value) throw new Error(reason);
}
export function validName(name: string) {
  return /^[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_.\u4e00-\u9fff-]{0,127}$/u.test(name)
    && new TextEncoder().encode(name).length <= 240;
}
function encode(bytes: Uint8Array) {
  let binary = '';
  for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return btoa(binary);
}
async function hash(run: Chunk, size: number, read: (start: number, end: number) => Promise<ArrayBuffer>, progress: Progress) {
  progress('核对 SHA-256', 0, size);
  if (globalThis.crypto?.subtle) {
    const digest = await crypto.subtle.digest('SHA-256', await read(0, size));
    return Array.from(new Uint8Array(digest), v => v.toString(16).padStart(2, '0')).join('');
  }
  // Browsers omit SubtleCrypto on an HTTP intranet. The authenticated session hashes a separate pass.
  let offset = 0;
  do {
    const part = new Uint8Array(await read(offset, Math.min(size, offset + block)));
    check(part.length === Math.min(size - offset, block));
    const result = await run({ action: 'hash', offset, size, data: encode(part) });
    offset += part.length;
    check(result.offset === offset);
    progress('核对 SHA-256', offset, size);
    if (offset === size && result.digest && hex.test(result.digest)) return result.digest;
  } while (offset < size);
  throw new Error('没有收到文件 SHA-256');
}

export async function sendFile(run: Chunk, file: File, name: string, progress: Progress) {
  check(validName(name) && file.size <= maxBytes, '请检查文件名和大小（最多 128 MiB）');
  const size = file.size;
  const read = (a: number, b: number) => file.slice(a, b).arrayBuffer();
  const digest = await hash(run, size, read, progress);
  const target = { name, size, digest };
  const state = await run({ action: 'status', ...target });
  if (state.complete) {
    check(state.digest === digest && state.offset === size);
    return digest;
  }
  let { offset, stamp } = state;
  check(typeof offset === 'number' && Number.isSafeInteger(offset) && offset >= 0 && offset <= size);
  check(stamp && (hex.test(stamp) || (offset === 0 && stamp === 'new')));
  if (offset > 0) check(state.digest === await hash(run, offset, read, progress), '远端断点与源文件不符，请联系管理员');
  progress('上传', offset, size);
  while (offset < size) {
    const part = new Uint8Array(await read(offset, Math.min(size, offset + block)));
    check(part.length === Math.min(size - offset, block), '源文件已变化');
    const next = await run({ action: 'put', ...target, offset, stamp, data: encode(part) });
    check(next.offset === offset + part.length && next.stamp && hex.test(next.stamp));
    offset += part.length;
    stamp = next.stamp;
    progress('上传', offset, size);
  }
  const done = await run({ action: 'commit', ...target, stamp });
  check(done.complete && done.digest === digest && done.offset === size, '未确认远端写入，请重新核对');
  return digest;
}

export async function receiveFile(run: Chunk, name: string, memory: Memory, progress: Progress) {
  check(validName(name));
  const { size, digest, stamp } = await run({ action: 'stat', name });
  check(typeof size === 'number' && Number.isSafeInteger(size) && size >= 0 && size <= maxBytes);
  check(digest && hex.test(digest) && stamp && hex.test(stamp));
  const previous = memory.current;
  if (previous) check(previous.name === name && previous.size === size && previous.digest === digest
    && previous.stamp === stamp, '源文件已变化，请清除本地断点后重试');
  const parts = previous?.parts ?? [];
  const pending = { size, name, digest, stamp, parts };
  memory.current = pending;
  let offset = parts.reduce((sum, part) => sum + part.length, 0);
  progress('下载', offset, size);
  while (offset < size) {
    const next = await run({ action: 'get', name, offset, stamp });
    check(next.data && next.stamp === stamp && next.data.length <= 699052 && memory.current === pending);
    const bytes = Uint8Array.from(atob(next.data), char => char.charCodeAt(0));
    check(bytes.length === Math.min(block, size - offset) && next.offset === offset + bytes.length);
    parts.push(bytes);
    offset += bytes.length;
    progress('下载', offset, size);
  }
  const read = async (a: number, b: number) => {
    if (b - a <= block) return parts[a / block]?.buffer ?? new ArrayBuffer(0);
    const bytes = new Uint8Array(size);
    parts.forEach((part, index) => bytes.set(part, index * block));
    return bytes.buffer;
  };
  check(await hash(run, size, read, progress) === digest && memory.current === pending, '下载摘要不匹配，请清除本地断点后重试');
  return { digest, blob: new Blob(parts, { type: 'application/octet-stream' }) };
}
