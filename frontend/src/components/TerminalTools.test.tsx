import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { buildCapture, readCapture, safeReplayText } from './terminalCapture';
import { TerminalTools } from './TerminalTools';

describe('SSH 录像与文件', () => {
  afterEach(() => vi.useRealTimers());

  it('按原时间播放输出，导入文件不允许嵌入终端控制或命令事件', () => {
    const capture = buildCapture();
    expect(capture.frames).toHaveLength(0);
    capture.add('first', 0);
    capture.add('\x1b[0;31msecond\x1b[0m', 50);
    expect(readCapture(JSON.stringify(capture)).frames).toEqual([[0, 'first'], [50, 'second']]);
    const inject = '\x1b]52;c;clipboard\x07<script>alert()</script>\u202e';
    expect(safeReplayText(inject)).toEqual('<script>alert()</script>');
    const tamper = (frames: unknown) => readCapture(JSON.stringify({ ...capture, frames }));
    expect(() => tamper([[0, 'data'], [1, 'id', 'input']])).toThrow();
    expect(() => tamper([[2, 'a'], [1, 'b']])).toThrow();
    expect(() => tamper([[1, 'x'.repeat(1100000)]])).toThrow();
  });

  it('录像需本人确认，只在录制期间收集输出，断开后可回放并主动清空', () => {
    const output = { current: null } as { current: ((text: string) => void) | null };
    const props = { output, transfer: { current: null }, viaJump: false, files: false };
    const view = render(<TerminalTools {...props} connected />);
    expect(output.current).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '本地录像' }));
    expect(screen.getByText(/回显/)).toBeInTheDocument();
    expect(output.current).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '确认开始录制' }));
    act(() => output.current?.('录制输出'));
    view.rerender(<TerminalTools {...props} connected={false} />);
    expect(output.current).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '本地录像' }));
    expect(screen.getByRole('button', { name: '导出录像' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: '播放' }));
    expect(screen.getByText('录制输出')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '清空录像' }));
    expect(screen.queryByText('录制输出')).not.toBeInTheDocument();
  });

  it('没有文件授权不显示传输，受管连接只接受单个文件名', () => {
    const transfer = vi.fn();
    const props = { output: { current: null }, transfer: { current: transfer }, viaJump: true, connected: true };
    const view = render(<TerminalTools {...props} files={false} />);
    expect(screen.getByText('经跳板')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '文件传输' })).not.toBeInTheDocument();
    view.rerender(<TerminalTools {...props} files />);
    fireEvent.click(screen.getByRole('button', { name: '文件传输' }));
    fireEvent.change(screen.getByLabelText('远端文件名'), { target: { value: '../data' } });
    expect(screen.getByRole('button', { name: '下载文件' })).toBeDisabled();
    expect(transfer).not.toHaveBeenCalled();
  });
});
