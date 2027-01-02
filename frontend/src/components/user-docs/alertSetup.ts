import type { UserDocEntry } from './types';

export const alertSetupDocs: UserDocEntry[] = [
  {
    id: 'alertmanager-setup', group: 'onboarding', title: 'Alertmanager 告警接入', page: 'alerts',
    purpose: '把 Prometheus 告警送入平台。Alertmanager 的普通 Webhook 不生成平台要求的动态签名，需要部署项目提供的签名中继。',
    requirements: ['需要平台管理员和获准的已启用测试资产。演练会产生真实平台告警，请先核对通知接收人和自动诊断策略。只看主机告警可用“第一台服务器与告警”。',
      '在同一台 Linux 监控机以同一专用普通账号打开四个 Bash 终端。需要完整源码、Python 3.11+、可达的受信平台地址。演练只监听回环，不需要额外的 Docker 网络或 Node Exporter。'],
    links: [
      { label: 'Prometheus 与 Alertmanager 下载', href: 'https://prometheus.io/download/' },
      { label: '告警规则', href: 'https://prometheus.io/docs/prometheus/latest/configuration/alerting_rules/' },
      { label: 'Prometheus 配置与热加载', href: 'https://prometheus.io/docs/prometheus/latest/configuration/configuration/' },
      { label: 'Alertmanager 路由与 Webhook 配置', href: 'https://prometheus.io/docs/alerting/latest/configuration/' },
    ],
    steps: ['进入“监控告警 → 活动告警 → 接入连接器”。新建连接器，命名并选 Prometheus，创建后立即将一次性密钥交给中继管理员。在“接入说明”复制接收路径，补齐实际平台协议、域名和端口。',
      '点“接入预检”，把样例里的资产地址改为已登记的 host，运行预检。单独确认来源、资产匹配、只读授权与邮件条件。生成测试请求只展示样例。',
      '终端 1 从源码根目录新建私有演练目录和独立入站令牌，已有目录请勿覆盖。替换中继的完整接收地址；若在默认回环平台本机演练，可用 http://127.0.0.1:18163 加接收路径。启动时在隐藏提示中输入签名密钥，不能复用入站令牌。',
      '按官方链接下载相应架构的 Prometheus 和 Alertmanager，核验摘要、解压。将 prometheus、promtool、alertmanager、amtool 四个可执行文件放入 $HOME/ops-delivery-lab。将下方三个 YAML 文件也放在这里，两处 192.0.2.11 同步换成平台测试资产的 IP。',
      '终端 2 检查中继和配置并启动 Alertmanager。终端 3 启动演练 Prometheus，约两分钟后看“接收记录”的时间和结果，到“外部告警研判”搜索“平台告警链路验收”。OpsDeliveryTest 是监控端的规则名。',
      '保持前三个终端运行。在终端 4 编辑演练目录的 ops-delivery.rules.yml，仅将表达式改为 expr: vector(1) == 0，保留规则名和标签。执行下方校验与热加载命令，核对终端 3 的重载结果。',
      '等原告警出现源恢复信号，再人工验证并关闭告警。最后依次在终端 3、2、1 用 Ctrl+C 结束演练。'],
    commands: [
      { title: '终端 1：从源码根目录准备独立演练目录，仅执行一次', text: `umask 077
mkdir -m 700 "$HOME/ops-delivery-lab" &&
cp deploy/alert-relay/alert_relay.py "$HOME/ops-delivery-lab/" &&
cd "$HOME/ops-delivery-lab" &&
python3 -I -B -c 'import secrets; print(secrets.token_hex(32))' > inbound-token` },
      { title: '终端 1：先替换完整接收地址，再用 Bash 启动中继', text: `(
  cd "$HOME/ops-delivery-lab" || exit 1
  export ALERT_RELAY_TARGET_URL=https://ops.example.org/api/v1/alert-ingest/CONNECTOR_ID
  export ALERT_RELAY_INBOUND_TOKEN_FILE=./inbound-token
  export ALERT_RELAY_LISTEN_HOST=127.0.0.1
  export ALERT_RELAY_LISTEN_PORT=18080
  read -rs -p '连接器签名密钥：' ALERT_RELAY_SECRET || exit 1
  export ALERT_RELAY_SECRET
  exec python3 -I -B alert_relay.py
)` },
      { title: '终端 2：检查中继进程，确认返回 ok', text: `python3 -I -B -c 'import urllib.request as u; print(u.urlopen("http://127.0.0.1:18080/healthz", timeout=3).read().decode())'` },
      { title: '仅演练：alertmanager.yml，替换测试资产地址', text: `route:
  receiver: 'test-only'
  group_by: ['alertname', 'instance']
  group_wait: 5s
  group_interval: 15s
  routes:
    - receiver: linux-ops
      matchers:
        - 'alertname="OpsDeliveryTest"'
        - 'instance="192.0.2.11:9100"'
receivers:
  - name: 'test-only'
  - name: linux-ops
    webhook_configs:
      - url: http://127.0.0.1:18080/alertmanager
        send_resolved: true
        http_config:
          follow_redirects: false
          authorization:
            type: Bearer
            credentials_file: ./inbound-token` },
      { title: '仅演练：prometheus.yml', text: `global:
  evaluation_interval: 15s
alerting:
  alertmanagers:
    - static_configs:
        - targets: ['127.0.0.1:19093']
rule_files:
  - ops-delivery.rules.yml` },
      { title: '仅演练：ops-delivery.rules.yml，替换同一测试资产地址', text: `groups:
  - name: ops-delivery
    rules:
      - alert: OpsDeliveryTest
        expr: vector(1) == 1
        for: 1m
        labels:
          instance: '192.0.2.11:9100'
          severity: low
        annotations:
          summary: "平台告警链路验收"` },
      { title: '终端 2：检查三份配置后启动 Alertmanager', text: `cd "$HOME/ops-delivery-lab" &&
./amtool check-config alertmanager.yml &&
./promtool check rules ops-delivery.rules.yml &&
./promtool check config prometheus.yml &&
./alertmanager --config.file=alertmanager.yml --web.listen-address=127.0.0.1:19093 --cluster.listen-address=` },
      { title: '终端 3：用 Bash 启动演练 Prometheus，会生成一条真实测试告警', text: `(
  cd -P "$HOME/ops-delivery-lab" || exit 1
  echo "$BASHPID" > prometheus-test.pid || exit 1
  exec ./prometheus --config.file=prometheus.yml --web.listen-address=127.0.0.1:19090
)` },
      { title: '终端 4：修改恢复条件后，用 Bash 校验并仅重载演练实例', text: `(
  cd -P "$HOME/ops-delivery-lab" || exit 1
  ./promtool check rules ops-delivery.rules.yml || exit 1
  ./promtool check config prometheus.yml || exit 1
  read -r pid < prometheus-test.pid || exit 1
  [[ "$pid" =~ ^[1-9][0-9]*$ ]] || exit 1
  [[ "$(readlink -f "/proc/$pid/exe")" == "$PWD/prometheus" ]] || exit 1
  [[ "$(readlink -f "/proc/$pid/cwd")" == "$PWD" ]] || exit 1
  kill -HUP "$pid"
)` },
    ],
    checks: ['中继 /healthz 只确认进程存活。中继返回 202 后，再核对平台记录中的来源、资产、时间和恢复事件。',
      '中继 401 检查入站令牌。平台 401 核对签名密钥和时钟，404 核对路径和资产，409 核对连接器状态和重复请求，422 核对字段。'],
    notes: ['中继从 Alertmanager 批次中拆出单条消息再签名。平台收到 resolved 只记录源恢复，仍要按流程验证和关闭。',
      '演练配置忽略非测试告警，不能覆盖已有服务配置。已有环境仅合并目标、规则、子路由与接收器，保留原有默认路由。跨机中继须用受信 HTTPS 入口。'],
    related: ['prometheus-nodes', 'webhook-setup', 'notifications', 'diagnostics'],
  },
  {
    id: 'webhook-setup', group: 'onboarding', title: 'Zabbix 与通用 Webhook', page: 'alerts',
    purpose: '通过平台提供的 Zabbix 7.0 媒介模板接收故障和恢复。其他系统可用通用 Webhook，不需要部署 Prometheus。',
    requirements: ['准备已启用的目标资产、平台站点地址，以及可按请求生成签名的服务端媒介。普通静态 Webhook 无法完成动态验签。'],
    links: [
      { label: 'Zabbix 下载和安装', href: 'https://www.zabbix.com/download' },
      { label: 'Zabbix Webhook 媒介', href: 'https://www.zabbix.com/documentation/current/en/manual/config/notifications/media/webhook' },
    ],
    steps: ['监控告警 → 活动告警 → 接入连接器 → 新建连接器，选择 Zabbix。创建时保存一次性密钥。在“接入预检”用测试资产 IP 替换示例地址，核对匹配结果。',
      '管理员打开“接入说明”，下载 Zabbix 媒介并复制密钥宏名称。到 Zabbix 7.0 的“管理 → 宏”添加同名秘密文本宏，值填该连接器密钥。导出的 JSON 不含密钥。',
      '到 Zabbix“告警 → 媒介类型 → 导入”选择 JSON。核对 url 为服务器可达的受信 HTTPS 完整接收地址。host 默认取 {HOST.IP}，按平台实际登记选择地址宏。',
      '给有该主机读取权限的接收用户添加此媒介，收件人填 linux-ops。创建触发器动作，在操作和恢复操作中都选择该用户和媒介。限定测试主机，核对告警和恢复出现在同一事件时间线。',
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
    notes: ['Zabbix 模板通过 {EVENT.ID} 关联两次投递。已接通的通用 Webhook 继续用原连接器完成恢复。轮换密钥后同步更新宏。只收到源恢复信号不会自动关闭告警。'],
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
