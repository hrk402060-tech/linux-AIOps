import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { receiveFile, sendFile, type Chunk, type PartialFile } from './terminalExchange';

const bytes = new Uint8Array(524289).fill(98);
const hash = 'd98def880acf4c30e2e46bb7651e226f39e7348d26fcd4dcded6adbddd05c580';
const prefix = '8a36bc0c3c9a19688169093a56df45e535bc09016161a330498f9a596ef41719';
beforeEach(async () => {
  const { webcrypto } = await vi.importActual<{ webcrypto: Crypto }>('node:crypto');
  vi.stubGlobal('crypto', webcrypto);
});
afterEach(() => vi.unstubAllGlobals());
const stamp = '4'.repeat(64);
function file() {
  return {
    size: bytes.length,
    slice: (start: number, end: number) => ({ arrayBuffer: () => bytes.slice(start, end).buffer }),
    arrayBuffer: () => bytes.slice().buffer,
  } as unknown as File;
}

it('核实上传断点后仅发送剩余分块，最终回执丢失时只读核对', async () => {
  const actions: string[] = [];
  let published = false;
  const run: Chunk = async frame => {
    actions.push(frame.action);
    if (frame.action === 'status') return published ? { complete: true, digest: hash, offset: bytes.length }
      : { offset: 524288, stamp, digest: prefix };
    if (frame.action === 'put') {
      expect(frame.data).toBe('Yg==');
      expect(frame.offset).toBe(524288);
      return { offset: bytes.length, stamp };
    }
    if (frame.action === 'commit') { published = true; throw new Error('断网'); }
    throw new Error('unexpected');
  };
  await expect(sendFile(run, file(), 'a.bin', vi.fn())).rejects.toThrow('断网');
  await expect(sendFile(run, file(), 'a.bin', vi.fn())).resolves.toBe(hash);
  expect(actions).toEqual(['status', 'put', 'commit', 'status']);
});

it('普通 HTTP 使用管理端逐块核对上传文件的 SHA-256', async () => {
  vi.stubGlobal('crypto', {});
  const actions: string[] = [];
  const run: Chunk = async frame => {
    actions.push(frame.action);
    if (frame.action === 'hash') {
      if (frame.offset === 0) return { offset: 524288 };
      return { offset: bytes.length, digest: hash };
    }
    expect(frame.digest).toBe(hash);
    return { complete: true, offset: bytes.length, digest: hash };
  };
  await expect(sendFile(run, file(), 'b.bin', vi.fn())).resolves.toBe(hash);
  expect(actions).toEqual(['hash', 'hash', 'status']);
});

it('断点不符不追加，下载文件变更不拼接', async () => {
  const invalid = vi.fn().mockResolvedValue({ offset: 1, digest: hash, stamp });
  await expect(sendFile(invalid, file(), 'a.bin', vi.fn())).rejects.toThrow(/断点/);
  expect(invalid).toHaveBeenCalledTimes(1);
  const partial: PartialFile = { name: 'a.bin', digest: hash, stamp, size: bytes.length, parts: [bytes.slice(0, 524288)] };
  const changed = vi.fn().mockResolvedValue({ size: bytes.length, digest: hash, stamp: 'a'.repeat(64) });
  await expect(receiveFile(changed, 'a.bin', { current: partial }, vi.fn())).rejects.toThrow(/变化/);
  expect(changed).toHaveBeenCalledTimes(1);
});

it('断线后从最后确认位置继续下载并核验完整 SHA-256', async () => {
  const offsets: number[] = [];
  const saved: { current: PartialFile | null } = { current: null };
  const run: Chunk = async frame => {
    if (frame.action === 'stat') return { size: bytes.length, digest: hash, stamp };
    offsets.push(Number(frame.offset));
    if (offsets.length === 2) throw new Error('断网');
    const offset = frame.offset ?? 0;
    const part = bytes.slice(offset, offset + 524288);
    return { offset: offset + part.length, stamp, data: btoa('b'.repeat(part.length)) };
  };
  await expect(receiveFile(run, 'a.bin', saved, vi.fn())).rejects.toThrow('断网');
  expect(saved.current?.parts).toHaveLength(1);
  const result = await receiveFile(run, 'a.bin', saved, vi.fn());
  expect(result.digest).toBe(hash);
  expect(result.blob.size).toBe(bytes.length);
  expect(offsets).toEqual([0, 524288, 524288]);
});
