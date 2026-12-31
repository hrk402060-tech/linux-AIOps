import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  getAlertAnalyses, getAlertTimeline, getExternalAlert, getExternalAlerts,
  type AlertAnalysis, type AlertTimelineEntry, type ExternalAlert,
} from '../../api/externalAlerts';
import { resetResources } from '../../hooks/resourceStore';
import { ResourceVisibility } from '../../hooks/useResource';
import type { ReactNode } from 'react';
import { useExternalAlertData } from './useExternalAlertData';

vi.mock('../../api/externalAlerts', () => ({
  getAlertAnalyses: vi.fn(), getAlertTimeline: vi.fn(), getExternalAlert: vi.fn(), getExternalAlerts: vi.fn(),
}));
const item = { id: 'a', asset_id: 'alpha', title: '账单通知' } as ExternalAlert;
const timeline = [{ id: 1, alert_id: item.id, note: '已处理' }] as AlertTimelineEntry[];
const history = [{ id: 'a1', alert_id: item.id, asset_id: item.asset_id }] as AlertAnalysis[];
const mount = () => renderHook(() => useExternalAlertData({}, null, vi.fn()));
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getExternalAlerts).mockResolvedValue({ total: 0, items: [] });
  vi.mocked(getExternalAlert).mockResolvedValue(item);
  vi.mocked(getAlertTimeline).mockResolvedValue(timeline);
  vi.mocked(getAlertAnalyses).mockResolvedValue(history);
});

describe('外部告警只读详情', () => {
  it('慢时间线不阻塞主体和诊断历史', async () => {
    let finish!: (value: AlertTimelineEntry[]) => void;
    vi.mocked(getAlertTimeline).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    const { result } = mount();
    await act(async () => { void result.current.showDetail(item); });
    expect(result.current.detail?.alert).toBe(item);
    expect(result.current.detail?.analyses).toEqual(history);
    expect(result.current.detail?.timeline).toBeUndefined();
    await act(async () => finish(timeline));
    expect(result.current.detail?.timeline).toEqual(timeline);
  });

  it('时间线失败只重试时间线，真实空集与失败可区分', async () => {
    vi.mocked(getAlertTimeline).mockRejectedValueOnce(new Error('暂时不可用')).mockResolvedValueOnce([]);
    const { result } = mount();
    await act(async () => result.current.showDetail(item));
    expect(result.current.detail?.alert).toBe(item);
    expect(result.current.detail?.timeline).toBeUndefined();
    expect(result.current.detailAuthoritative).toBe(false);
    await act(async () => result.current.sections.timeline.refresh());
    expect(result.current.detail?.timeline).toEqual([]);
    expect(getExternalAlert).toHaveBeenCalledTimes(1);
    expect(getAlertAnalyses).toHaveBeenCalledTimes(1);
  });

  it('翻页失败保留原页、单独重试，主体与时间线不重复请求', async () => {
    const { result } = mount();
    await act(async () => result.current.showDetail(item));
    vi.mocked(getAlertAnalyses).mockRejectedValueOnce(new Error('暂时不可用')).mockResolvedValueOnce([]);
    await act(async () => result.current.showDetail(item, 2));
    expect(result.current.detail?.analysisPage).toBe(1);
    expect(result.current.detail?.analyses).toEqual(history);
    expect(getExternalAlert).toHaveBeenCalledTimes(1);
    expect(getAlertTimeline).toHaveBeenCalledTimes(1);
    await act(async () => result.current.sections.history.refresh());
    expect(result.current.detail?.analysisPage).toBe(2);
    expect(result.current.detail?.analyses).toEqual([]);
  });

  it('身份失效后不能保留主体和时间线', async () => {
    const { result } = mount();
    await act(async () => result.current.showDetail(item));
    expect(result.current.detail?.alert).toBe(item);
    act(() => resetResources());
    expect(result.current.detail).toBeNull();
    expect(result.current.detailAuthoritative).toBe(false);
  });

  it('关闭后中断在途读取，迟到结果不重新打开详情', async () => {
    let finish!: (value: ExternalAlert) => void;
    vi.mocked(getExternalAlert).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    const { result } = mount();
    await act(async () => { void result.current.showDetail(item); });
    await act(async () => result.current.closeDetail());
    expect(vi.mocked(getExternalAlert).mock.calls[0][1]?.aborted).toBe(true);
    await act(async () => finish(item));
    expect(result.current.detail).toBeNull();
  });

  it('离开可见页后释放详情，返回不自动打开', async () => {
    let visible = true;
    const wrapper = ({ children }: { children: ReactNode }) =>
      <ResourceVisibility.Provider value={visible}>{children}</ResourceVisibility.Provider>;
    const { result, rerender } = renderHook(() => useExternalAlertData({}, null, vi.fn()), { wrapper });
    await act(async () => result.current.showDetail(item));
    expect(result.current.detail?.alert).toBe(item);
    visible = false;
    rerender();
    expect(result.current.detail).toBeNull();
    await act(async () => { await Promise.resolve(); });
    visible = true;
    rerender();
    expect(result.current.detailOpen).toBe(false);
    expect(result.current.sections.timeline.data).toBeUndefined();
    expect(vi.mocked(getAlertTimeline).mock.calls[0][1]?.aborted).toBe(true);
  });

  it('时间线来自另一条告警时不展示其内容或保留错误的抽屉', async () => {
    vi.mocked(getAlertTimeline).mockResolvedValueOnce([{ ...timeline[0], alert_id: 'other' }]);
    const { result } = mount();
    await act(async () => result.current.showDetail(item));
    expect(result.current.detail).toBeNull();
    expect(result.current.detailOpen).toBe(false);
  });

  it('仅携带告警编号的深链翻页沿用已核对的资产，不重新请求详情', async () => {
    const { result } = mount();
    await act(async () => result.current.showDetail({ id: item.id }));
    await act(async () => result.current.showDetail(item, 2));
    expect(result.current.detail?.analysisPage).toBe(2);
    expect(getExternalAlert).toHaveBeenCalledTimes(1);
    expect(getAlertTimeline).toHaveBeenCalledTimes(1);
    expect(getAlertAnalyses).toHaveBeenLastCalledWith(item.id, 20, 20, undefined, expect.any(AbortSignal));
  });
});
