import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ConfigProvider } from 'antd';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PlatformUserDocs } from './PlatformUserDocs';
import { userDocs } from './user-docs';
import type { PageKey } from '../App';
import { platformPageHref, requestedPlatformPage } from '../utils/userDocsNavigation';

const initialUrl = window.location.href;
afterEach(() => window.history.replaceState({}, '', initialUrl));

function renderDocs() {
  const navigate = vi.fn();
  render(<ConfigProvider theme={{ token: { motion: false } }}>
    <PlatformUserDocs onNavigate={navigate} />
  </ConfigProvider>);
  return navigate;
}

describe('使用文档', () => {
  it('远程首次登录使用和安装来源一致的 SSH 转发地址及端口', () => {
    window.history.replaceState({}, '', '/?view=docs&guide=install-network');
    renderDocs();
    const article = screen.getByRole('article', { name: '安装与网络准备' });
    const tunnel = article.textContent?.match(/-L (127\.0\.0\.1):(\d+):127\.0\.0\.1:(\d+)/);
    expect(tunnel).toBeTruthy();
    expect(tunnel?.[2]).toBe(tunnel?.[3]);
    expect(article).toHaveTextContent(`http://${tunnel?.[1]}:${tunnel?.[2]}`);
    expect(article).toHaveTextContent(/single --home \S+ --backend-network egress --check/);
  });

  it('告警示例中的本机监听地址、令牌和规则文件在各服务之间一致', () => {
    const guide = userDocs.find(doc => doc.id === 'alertmanager-setup');
    const commands = guide?.commands ?? [];
    const text = commands.map(command => command.text).join('\n');
    const relay = text.match(/ALERT_RELAY_LISTEN_HOST=(127\.0\.0\.1)\s+.*ALERT_RELAY_LISTEN_PORT=(\d+)/);
    const token = text.match(/ALERT_RELAY_INBOUND_TOKEN_FILE=([\w./-]+)/);
    const manager = text.match(/\.\/alertmanager .*--web.listen-address=(127\.0\.0\.1:\d+)/);
    expect(relay && token && manager).toBeTruthy();
    expect(text).toContain(`url: http://${relay?.[1]}:${relay?.[2]}/alertmanager`);
    expect(text).toContain(`credentials_file: ${token?.[1]}`);
    expect(text).toContain(`targets: ['${manager?.[1]}']`);
    expect(text).toContain('./promtool check rules ops-delivery.rules.yml');
    const summary = text.match(/summary: "([^"]+)"/)?.[1];
    expect(summary).toBeTruthy();
    expect(guide?.steps.join(' ')).toContain(`搜索“${summary}”`);
    expect(text).toMatch(/rule_files:\s+- ops-delivery\.rules\.yml/);
    expect(text).toContain('./prometheus --config.file=prometheus.yml --web.listen-address=127.0.0.1:');
    expect(text).not.toMatch(/\b(?:alert-relay:8080|alertmanager:9093)\b/);
  });

  it('告警恢复在原演练实例上重载规则，先校验配置和进程身份', () => {
    const guide = userDocs.find(doc => doc.id === 'alertmanager-setup');
    const steps = guide?.steps.join(' ');
    expect(steps).toContain('expr: vector(1) == 0');
    expect(steps).not.toContain('停止演练 Prometheus');
    const reload = guide?.commands?.find(command => command.text.includes('kill -HUP'))?.text ?? '';
    expect(reload).toMatch(/promtool check rules ops-delivery\.rules\.yml[\s\S]+promtool check config prometheus\.yml[\s\S]+kill -HUP "\$pid"/);
    expect(reload).toContain('/proc/$pid/exe');
    expect(reload).toContain('/proc/$pid/cwd');
    expect(reload).not.toMatch(/\b(?:killall|pkill)\b/);
  });

  it('按文档链接直接进入指定章节，所有相关文章都可定位', () => {
    const previous = window.location.href;
    try {
      window.history.replaceState({}, '', '/?view=docs&guide=start-here');
      renderDocs();
      expect(screen.getByRole('article', { name: '新环境从这里开始' })).toBeVisible();
      const start = screen.getByRole('article');
      fireEvent.click(within(start).getByRole('button', { name: '第一台服务器与告警' }));
      expect(new URLSearchParams(window.location.search).get('guide')).toBe('first-host');
      const ids = new Set(userDocs.map(doc => doc.id));
      for (const doc of userDocs) {
        for (const id of doc.related ?? []) expect(ids.has(id), `${doc.id} → ${id}`).toBe(true);
        for (const link of doc.links ?? []) expect(new URL(link.href).protocol).toBe('https:');
      }
    } finally { window.history.replaceState({}, '', previous); }
  });

  it('首次接入可直接选用内置监控，按需前往官方安装说明和平台配置', () => {
    const navigate = renderDocs();
    const nav = screen.getByRole('navigation', { name: '文档导航' });
    fireEvent.click(within(nav).getByRole('button', { name: '新环境接入' }));
    const start = screen.getByRole('article', { name: '新环境从这里开始' });
    expect(start).toHaveTextContent('无需安装 Prometheus');
    fireEvent.click(within(start).getByRole('button', { name: 'Kubernetes 原生指标' }));
    const article = screen.getByRole('article', { name: 'Kubernetes 原生指标' });
    const link = within(article).getByRole('link', { name: /Metrics Server/ });
    expect(link).toHaveAttribute('href', 'https://github.com/kubernetes-sigs/metrics-server');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(article).toHaveTextContent('kubectl top nodes');
    expect(screen.getByRole('link', { name: '官方资料' })).toHaveAttribute('href', '#doc-links');
    fireEvent.click(within(article).getByRole('button', { name: '打开相关功能' }));
    expect(navigate).toHaveBeenCalledWith('kubernetes-clusters');
  });

  it('支持搜索工具名、官方域名和配置字段，切换接入说明时退出上一次搜索', () => {
    renderDocs();
    const search = screen.getByRole('textbox', { name: '搜索使用文档' });
    const directory = screen.getByRole('complementary', { name: '文档目录' });
    for (const term of ['node exporter', 'prometheus.io', 'KUBERNETES_PROMETHEUS_SOURCES']) {
      fireEvent.change(search, { target: { value: term } });
      fireEvent.click(within(directory).getByRole('button', { name: 'Prometheus 节点指标' }));
      expect(screen.getByRole('article')).toHaveTextContent('InternalIP');
    }
    fireEvent.click(within(screen.getByRole('article')).getByRole('button', { name: 'Alertmanager 告警接入' }));
    expect(search).toHaveValue('');
    const target = screen.getByRole('article', { name: 'Alertmanager 告警接入' });
    expect(target).toHaveTextContent('签名中继');
    expect(target).toHaveTextContent('接收记录');
    expect(target).toHaveTextContent('send_resolved: true');
  });

  it('覆盖全部现有入口及安全检查子功能，不新增移除的凭据入口', () => {
    const pages: PageKey[] = ['dashboard', 'server-monitoring', 'assets', 'cmdb', 'automation', 'terminal',
      'ops-assistant', 'patches', 'observability', 'probes', 'alerts', 'incidents',
      'scans', 'schedules', 'baselines', 'exposures', 'credential-risks', 'findings',
      'knowledge', 'agent', 'reports', 'system', 'security-settings', 'audit-log',
      'user-security', 'user-authorization', 'settings', 'kubernetes-clusters'];
    expect(new Set(userDocs.map((entry) => entry.page))).toEqual(new Set(pages));
    expect(userDocs.find((entry) => entry.id === 'cmdb')).toMatchObject({
      title: '业务服务', page: 'cmdb',
    });
    expect(new Set(userDocs.map((entry) => entry.id)).size).toBe(userDocs.length);
    for (const entry of userDocs) {
      expect(entry.purpose).toBeTruthy();
      expect(entry.requirements.length).toBeGreaterThan(0);
      expect(entry.steps.length).toBeGreaterThan(0);
      expect(entry.notes.length).toBeGreaterThan(0);
    }
  });

  it.each([
    ['个人 MFA', 'user-security'],
    ['用户与授权', 'user-authorization'],
    ['AI 配置', 'settings'],
    ['PostgreSQL 原生恢复', 'settings'],
    ['变更工单', 'kubernetes-clusters'],
    ['平台状态', 'system'],
  ] as const)('搜索“%s”后能打开正确的工作区', (term, page) => {
    const navigate = renderDocs();
    fireEvent.change(screen.getByRole('textbox', { name: '搜索使用文档' }), { target: { value: term } });
    const directory = screen.getByRole('complementary', { name: '文档目录' });
    fireEvent.click(within(directory).getByRole('button', { name: term }));
    const article = screen.getByRole('article', { name: term });
    fireEvent.click(within(article).getByRole('button', { name: '打开相关功能' }));
    expect(navigate).toHaveBeenCalledWith(page);
    const prev = window.location.href;
    try {
      window.history.replaceState({}, '', platformPageHref(navigate.mock.calls[0][0]));
      expect(requestedPlatformPage()).toBe(page);
    } finally {
      window.history.replaceState({}, '', prev);
    }
  });

  it('按文档站导航浏览四个分类、文章和章节目录', () => {
    renderDocs();
    const directory = screen.getByRole('complementary', { name: '文档目录' });
    for (const group of ['工作台', '监控告警', '安全中心', '系统管理']) {
      expect(within(directory).getByRole('button', { name: group })).toBeVisible();
    }
    for (const title of ['快速开始', '功能指南', '运维流程', '安全与权限']) {
      expect(screen.getByRole('button', { name: title })).toBeVisible();
    }
    expect(screen.getByRole('heading', { name: '作用' })).toBeVisible();
    expect(screen.getByRole('heading', { name: '需要准备' })).toBeVisible();
    expect(screen.getByRole('complementary', { name: '本文目录' })).toBeVisible();
    expect(screen.getByRole('link', { name: '作用' })).toHaveAttribute('href', '#doc-purpose');
    expect(screen.getByText(/uptime\s+free -m\s+df -P\s+df -Pi/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '安全与权限' }));
    expect(screen.getByRole('button', { name: '漏洞扫描' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '漏洞扫描' }));
    expect(screen.getByRole('heading', { name: '漏洞扫描', level: 1 })).toBeVisible();
    expect(screen.getByText(/纯版本号不能可靠推断 backport/)).toBeVisible();
  });

  it('只有一个顶部选中项，系统文档可访问，切换文章清除旧章节', () => {
    renderDocs();
    const nav = screen.getByRole('navigation', { name: '文档导航' });
    expect(within(nav).getByRole('button', { current: 'page' })).toHaveTextContent('快速开始');
    fireEvent.click(screen.getByRole('button', { name: '功能指南' }));
    expect(within(nav).getByRole('button', { current: 'page' })).toHaveTextContent('功能指南');
    window.history.replaceState({}, '', '/?view=docs#doc-notes');
    fireEvent.click(screen.getByRole('button', { name: '服务器资产' }));
    expect(window.location.hash).toBe('');
    fireEvent.click(screen.getByRole('button', { name: '系统管理' }));
    fireEvent.click(screen.getByRole('button', { name: 'AI 配置' }));
    expect(screen.getByRole('heading', { name: 'AI 配置', level: 1 })).toBeVisible();
  });

  it('键盘快捷键聚焦搜索，命令按原内容复制且没有网络请求', async () => {
    const clipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    const writeText = vi.fn().mockResolvedValue(undefined);
    const fetchMock = vi.fn();
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    vi.stubGlobal('fetch', fetchMock);
    try {
      renderDocs();
      fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
      expect(screen.getByRole('textbox', { name: '搜索使用文档' })).toHaveFocus();
      fireEvent.click(screen.getByRole('button', { name: /复制命令：目标服务器人工核验/ }));
      await screen.findByText('已复制');
      expect(writeText).toHaveBeenCalledWith('uptime\nfree -m\ndf -P\ndf -Pi');
      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      if (clipboard) Object.defineProperty(navigator, 'clipboard', clipboard);
      else Reflect.deleteProperty(navigator, 'clipboard');
      vi.unstubAllGlobals();
    }
  });

  it('HTTP 下回退复制并报告失败，清理临时输入框', async () => {
    const clipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    const execCommand = Object.getOwnPropertyDescriptor(document, 'execCommand');
    const copy = vi.fn().mockReturnValueOnce(true).mockReturnValue(false);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined });
    Object.defineProperty(document, 'execCommand', { configurable: true, value: copy });
    try {
      renderDocs();
      const button = screen.getByRole('button', { name: /复制命令：目标服务器人工核验/ });
      fireEvent.click(button);
      await screen.findByText('已复制');
      expect(document.querySelector('textarea')).toBeNull();
      fireEvent.click(button);
      await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('复制失败'));
      expect(document.querySelector('textarea')).toBeNull();
    } finally {
      if (clipboard) Object.defineProperty(navigator, 'clipboard', clipboard);
      else Reflect.deleteProperty(navigator, 'clipboard');
      if (execCommand) Object.defineProperty(document, 'execCommand', execCommand);
      else Reflect.deleteProperty(document, 'execCommand');
    }
  });

  it('搜索跨工作台匹配前置条件和命令，清空后恢复分类', async () => {
    renderDocs();
    const search = screen.getByRole('textbox', { name: '搜索使用文档' });
    for (const command of ['--askpass', 'SHOW GLOBAL STATUS', 'SLOWLOG GET 16', '/api/overview']) {
      fireEvent.change(search, { target: { value: command } });
      expect(screen.getByRole('button', { name: '只读诊断授权与执行' })).toBeVisible();
    }
    fireEvent.change(search, { target: { value: '  StrictHostKeyChecking  ' } });
    fireEvent.click(screen.getByRole('button', { name: '只读诊断授权与执行' }));
    await userEvent.click(await screen.findByRole('tab', { name: /SSH（Linux）只读查询/ }));
    expect(await screen.findByRole('tab', { name: /expanded SSH（Linux）只读查询/ })).toBeInTheDocument();
    expect(screen.getAllByText(/StrictHostKeyChecking=accept-new/).length).toBeGreaterThan(0);
    fireEvent.change(search, { target: { value: '配置批准网段' } });
    fireEvent.click(screen.getByRole('button', { name: 'API 拨测' }));
    expect(screen.getByText(/无需为批准网段修改 .env/)).toBeVisible();
    fireEvent.change(search, { target: { value: '不存在的功能abc' } });
    expect(screen.getByText('未找到相关文档')).toBeVisible();
    fireEvent.change(search, { target: { value: '' } });
    expect(screen.getByRole('button', { name: '快速开始' })).toBeVisible();
  });

  it('只读授权说明与命令仅展示，打开功能复用原 PageKey', () => {
    const navigate = renderDocs();
    fireEvent.click(screen.getByRole('button', { name: '运维流程' }));
    fireEvent.click(screen.getByRole('button', { name: '只读诊断授权与执行' }));
    expect(screen.getByText(/验证会真实采集/)).toBeVisible();
    expect(screen.getByText(/人工确认也不会把诊断授权升级为写权限/)).toBeVisible();
    const entry = screen.getByRole('article', { name: '只读诊断授权与执行' });
    fireEvent.click(within(entry).getByRole('button', { name: '打开相关功能' }));
    expect(navigate).toHaveBeenCalledWith('alerts');
    expect(screen.queryByRole('button', { name: /执行命令|自动授权/ })).not.toBeInTheDocument();
  });

  it('使用文档保留六类只读诊断命令与权限限制', async () => {
    renderDocs();
    fireEvent.click(screen.getByRole('button', { name: '运维流程' }));
    fireEvent.click(screen.getByRole('button', { name: '只读诊断授权与执行' }));
    for (const [title, content] of [
      ['SSH（Linux）只读查询', /StrictHostKeyChecking=accept-new/],
      ['Docker 只读查询', /当前项目未提供 Docker 代理安装器/],
      ['K8s 只读查询', /当前不采集节点、日志/],
      ['MySQL 只读查询', /SHOW GLOBAL STATUS/],
      ['Redis 只读查询', /SLOWLOG GET 16/],
      ['RabbitMQ 只读查询', /api\/overview/],
    ] as const) {
      await userEvent.click(screen.getByRole('tab', { name: new RegExp(title) }));
      expect((await screen.findAllByText(content)).length).toBeGreaterThan(0);
      if (title === 'K8s 只读查询') {
        expect(screen.getByText(/验证并续期/)).toHaveTextContent('不会扩大权限');
      }
    }
  });
});
