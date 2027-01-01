import type { UserDocEntry } from './types';

export const alertSetupDocs: UserDocEntry[] = [
  {
    id: 'alertmanager-setup', group: 'onboarding', title: 'Alertmanager 告警接入', page: 'alerts',
    purpose: '把 Prometheus 告警送入平台。Alertmanager 的普通 Webhook 不生成平台要求的动态签名，需要部署项目提供的签名中继。',
    requirements: ['已有匹配的启用资产、管理员账号。没有告警系统可先使用“第一台服务器与告警”。需要独立规则时再按官方文档部署 Prometheus 和 Alertmanager。'],
    links: [
      { label: 'Prometheus 与 Alertmanager 下载', href: 'https://prometheus.io/download/' },
      { label: '告警规则', href: 'https://prometheus.io/docs/prometheus/latest/configuration/alerting_rules/' },
      { label: 'Alertmanager 路由与 Webhook 配置', href: 'https://prometheus.io/docs/alerting/latest/configuration/' },
    ],
    steps: ['进入“监控告警 → 活动告警 → 接入连接器”。新建连接器，命名并选 Prometheus，创建后立即将一次性密钥交给中继管理员。在“接入说明”复制接收路径，补齐实际平台协议、域名和端口。',
      '点“接入预检”，把样例里的资产地址改为已登记的 host，运行预检。单独确认来源、资产匹配、只读授权与邮件条件。生成测试请求只展示样例。',
      '从完整源码的 deploy/alert-relay 目录构建中继。按下方配置注入服务端变量。另生成一份随机入站令牌文件，只读挂载到 Alertmanager 和中继，并确保各自运行账号可读。它和平台签名密钥必须不同。',
      '在 Alertmanager 的 receivers 合并下方配置，将测试子路由指向 linux-ops。已有路由先备份，保留原默认接收人。确认两个服务在同一私有网络，跨机改用受信 HTTPS 地址。',
      '在 Prometheus 的 alerting.alertmanagers 中登记 Alertmanager；在 rule_files 中加入经批准的测试规则。用 promtool 和 amtool 校验文件，按部署方式启动或重载服务。',
      '选一个已登记节点发送测试告警，保留 alertname、instance 和稳定 fingerprint。到连接器“接收记录”及“外部告警研判”核对同一条记录，再核对源恢复信号。'],
    commands: [
      { title: '在完整仓库根目录构建中继', text: 'docker build -t linux-ops-alert-relay:local deploy/alert-relay' },
      { title: '中继服务配置示例：在受控配置中替换占位符', text: `ALERT_RELAY_TARGET_URL=https://ops.example.org/api/v1/alert-ingest/CONNECTOR_ID
ALERT_RELAY_SECRET=REPLACE_WITH_CONNECTOR_SECRET
ALERT_RELAY_INBOUND_TOKEN_FILE=/run/secrets/alertmanager-relay-token
ALERT_RELAY_LISTEN_HOST=0.0.0.0
ALERT_RELAY_LISTEN_PORT=8080` },
      { title: '在已有监控私网中启动中继，按部署调整网络和文件路径', text: `docker run -d --name alert-relay --network ops-monitoring --restart unless-stopped \\
  --env-file /etc/ops-relay/relay.env \\
  --mount type=bind,src=/etc/ops-relay/inbound-token,dst=/run/secrets/alertmanager-relay-token,readonly \\
  linux-ops-alert-relay:local` },
      { title: 'Prometheus：将 Alertmanager 地址合并到 prometheus.yml，替换为可达服务', text: `alerting:
  alertmanagers:
    - static_configs:
        - targets: ['alertmanager:9093']` },
      { title: 'Alertmanager：与中继共用私有网络时的接收器', text: `receivers:
  - name: linux-ops
    webhook_configs:
      - url: http://alert-relay:8080/alertmanager
        send_resolved: true
        http_config:
          follow_redirects: false
          authorization:
            type: Bearer
            credentials_file: /run/secrets/alertmanager-relay-token` },
      { title: '在各服务目录校验相应配置', text: 'promtool check config prometheus.yml\namtool check-config alertmanager.yml' },
    ],
    checks: ['中继 /healthz 只确认进程存活。中继返回 202 后，再核对平台记录中的来源、资产、时间和恢复事件。',
      '中继 401 检查入站令牌。平台 401 核对签名密钥和时钟，404 核对路径和资产，409 核对连接器状态和重复请求，422 核对字段。'],
    notes: ['中继从 Alertmanager 批次中拆出单条消息再签名。平台收到 resolved 只记录源恢复，仍要按流程验证和关闭。',
      '示例要求先准备 ops-monitoring 私有网络、受限的 relay.env 及独立的入站令牌文件。令牌可用 openssl rand -hex 32 生成，须由中继和 Alertmanager 各自的运行用户读取。完整测试路由见仓库 docs/new-environment.md。'],
    related: ['prometheus-nodes', 'webhook-setup', 'notifications', 'diagnostics'],
  },
  {
    id: 'webhook-setup', group: 'onboarding', title: 'Zabbix 与通用 Webhook', page: 'alerts',
    purpose: '已有 Zabbix 或其他监控系统时，通过签名媒介或适配器发送告警。不需要同时部署 Prometheus。',
    requirements: ['准备已启用的目标资产、平台站点地址，以及可按请求生成签名的服务端媒介。普通静态 Webhook 无法完成动态验签。'],
    links: [
      { label: 'Zabbix 下载和安装', href: 'https://www.zabbix.com/download' },
      { label: 'Zabbix Webhook 媒介', href: 'https://www.zabbix.com/documentation/current/en/manual/config/notifications/media/webhook' },
    ],
    steps: ['监控告警 → 活动告警 → 接入连接器 → 新建连接器。已有 Zabbix 事件可选 Zabbix；要同时传送发生与恢复，从第一次发送起就选通用 Webhook。',
      '创建后将一次性密钥存入发送端的密钥管理器。打开“接入说明”取得相对路径，拼到平台地址后。用平台样例运行“接入预检”，核对资产解析。',
      'Zabbix 端在媒介类型建立自定义 Webhook 或配置独立适配器，关联通知用户和触发器动作。专用格式映射 eventid、name、severity、host，可带 operational_data。专用映射不读取恢复状态。',
      '通用格式请参考下方单条事件。external_id 在同一事件的触发与恢复中保持一致；资产使用 asset_id、asset_host 或 instance 之一。severity 用 critical、high、medium 或 low。',
      '每次用新的 nonce 和当前 Unix 秒时间戳，按“接入说明”对时间戳、随机值和原始 UTF-8 正文签名。用 POST 提交，签名后不再格式化正文。'],
    commands: [
      { title: '通用 Webhook：替换为测试资产和独立事件编号', text: `{
  "external_id": "demo-memory-001",
  "title": "内存告警接入验证",
  "severity": "high",
  "asset_host": "192.0.2.11",
  "source_status": "firing"
}` },
      { title: '接收协议：占位符由服务端签名媒介生成', text: `POST /api/v1/alert-ingest/CONNECTOR_ID
Content-Type: application/json
X-Alert-Timestamp: UNIX_SECONDS
X-Alert-Nonce: NEW_NONCE
X-Alert-Signature: sha256=LOWERCASE_HEX

HMAC-SHA256(secret, timestamp + "." + nonce + "." + raw_body)` },
    ],
    checks: ['初次入库通常返回 201，重复或已有关联的恢复事件返回 200。用同一连接器、同一资产和编号发送 source_status=resolved，核对原告警时间线。',
      '401 核对时钟和原始正文；413 检查单条正文是否超过 64 KiB。预检没有真实投递，必须到“接收记录”核对。'],
    notes: ['项目的 Alertmanager 中继只解析 Alertmanager 格式，不是 Zabbix 插件。“通知设置 → 消息渠道”是平台向外发送通知的入口。'],
    related: ['alertmanager-setup', 'external-alerts', 'channels'],
  },
  {
    id: 'optional-services', group: 'onboarding', title: '通知、账号与模型', page: 'settings',
    purpose: '本地账号和站内告警可独立使用。需要发送消息、企业登录或模型分析时，再向对应服务管理员申请接入参数。',
    requirements: ['使用管理员账号。首次验证使用测试收件人、测试账号和不含业务数据的模型问题，保留可登录的本地管理员。'],
    links: [
      { label: 'OpenLDAP 管理指南', href: 'https://www.openldap.org/doc/admin26/' },
      { label: 'Keycloak 管理与客户端配置', href: 'https://www.keycloak.org/documentation' },
    ],
    steps: ['邮件：系统设置 → 通知设置 → 邮件。填写 SMTP 服务器、端口、服务商要求的 SSL/TLS 或 STARTTLS、发件人、认证资料和收件人。启用并保存，再发送测试邮件。',
      '消息渠道：在“消息渠道”填写接收端提供的 HTTPS Webhook 地址和可选认证密钥，启用、保存，点击“测试已保存渠道”，到对端确认。再核对“投递规则”。',
      'LDAP / AD：系统设置 → 认证设置，填写 LDAP 地址、加密方式、查询根 DN、绑定账号 DN 和绑定密码。例：ldaps://directory.example.org:636，查询根 dc=example,dc=org，过滤器 (uid={username})。过滤器只含一个 {username}，用户名和唯一身份属性按目录结构填写。先“测试当前配置”，再“保存连接”。',
      'OIDC：在身份提供方注册客户端，登记与平台完全一致的登录回调地址，例如 https://ops.example.org/api/v1/auth/identity/oidc/callback。填写 HTTPS 发行方地址、Client ID、Client Secret 和回调地址，测试并保存。到“用户与授权”完成外部身份绑定。',
      'AI：系统设置 → AI 设置 → 模型连接。按获准服务的接口填地址、模型名、API Key 和超时，保存并测试；再到“场景与上下文”核对启用的场景。'],
    checks: ['邮件和 Webhook 要到接收端核对。业务投递状态在“监控告警 → 活动告警 → 管理员通知”。',
      '用另一浏览器验证外部账号登录及资产范围。模型测试通过后再分别打开需要的助手做一次简单问答。'],
    notes: ['SMTP 和模型服务没有统一的服务器地址，按服务提供方资料填写。身份连接成功不自动创建权限。'],
    related: ['channels', 'identity', 'users', 'ai-settings'],
  },
];
