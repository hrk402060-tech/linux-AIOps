import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Form } from 'antd';
import { describe, expect, it, vi } from 'vitest';
import { ProbeTargets, EndpointResults } from './ProbeTargets';

describe('按批准地址检查', () => {
  it('requires explicit VIP approval and discards it on a mode change', async () => {
    const save = vi.fn();
    render(<Form onFinish={save}>
      <ProbeTargets assets={[]} primary="app" />
      <button type="submit">保存</button>
    </Form>);
    fireEvent.click(screen.getByText('负载均衡 VIP'));
    fireEvent.change(screen.getByRole('textbox', { name: /负载均衡地址/ }), {
      target: { value: '192.0.2.50\n192.0.2.51' },
    });
    fireEvent.click(screen.getByText('保存'));
    await screen.findByText('请确认批准上述地址');
    expect(save).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByText('保存'));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][0].targets).toEqual({
      kind: 'vip', addresses: ['192.0.2.50', '192.0.2.51'], approved: true,
    });
    fireEvent.click(screen.getByText('多服务器域名'));
    expect(screen.queryByRole('checkbox')).toBeNull();
    fireEvent.click(screen.getByText('负载均衡 VIP'));
    expect(screen.getByRole('checkbox')).not.toBeChecked();
    expect(screen.getByRole('textbox', { name: /负载均衡地址/ })).toHaveValue('');
    fireEvent.click(screen.getByText('单服务器'));
    fireEvent.click(screen.getByText('保存'));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    expect(save.mock.calls[1][0].targets).toBeUndefined();
  });

  it('does not collapse a failing address into the group result', () => {
    render(<EndpointResults items={[
      { address: '192.0.2.40', status: 'healthy', http_status: 200, latency_ms: 18, error_code: null },
      { address: '192.0.2.41', status: 'unhealthy', http_status: 503, latency_ms: 34, error_code: 'http_status_mismatch' },
    ]} />);
    expect(screen.getByText('192.0.2.40').parentElement).toHaveTextContent('200');
    expect(screen.getByText('192.0.2.41').parentElement).toHaveTextContent('503');
  });
});
