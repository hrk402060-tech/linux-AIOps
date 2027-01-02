import { Button, Space, Typography } from 'antd';
import { Download } from 'lucide-react';
import { zabbixMacro, zabbixMedia } from './zabbixMedia';

export function ZabbixDownload({ id }: { id: string }) {
  const template = JSON.stringify(zabbixMedia(id, window.location.origin), null, 2);
  return <Space direction="vertical" size={6} style={{ maxWidth: '100%' }}>
    <Button icon={<Download size={15} />} download={`linux-ops-${id}.json`}
      href={`data:application/json;charset=utf-8,${encodeURIComponent(template)}`}>
      下载 Zabbix 媒介
    </Button>
    <div>签名密钥宏：<Typography.Text code copyable style={{ overflowWrap: 'anywhere' }}>
      {zabbixMacro(id)}
    </Typography.Text></div>
    {window.location.protocol !== 'https:' && <Typography.Text type="warning">
      当前站点使用 HTTP。导入后将 url 改为 Zabbix 可访问的受信 HTTPS 接收地址。
    </Typography.Text>}
    <a href="/?view=docs&guide=webhook-setup" target="_blank" rel="noopener noreferrer">Zabbix 7.0 配置与验证</a>
  </Space>;
}
