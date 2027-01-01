# 新环境接入指南

首次部署综合站，从第 1 节开始。**只需要 Linux 主机监控时，完成第 1、2 节即可**。不要求预装 Prometheus、Grafana、Zabbix、Kubernetes 或外部数据库。已有监控系统时保留原系统，只对接需要的数据。登录后也可点 **使用文档 → 新环境接入**。

直接访问：在本站地址后加 `/?view=docs&guide=start-here`。切换文章时地址会更新，可将当前链接发给具有平台访问权限的同事。

| 目标 | 需要什么 | 配置入口 |
| --- | --- | --- |
| CPU、内存、磁盘、在线状态、阈值告警 | 受管 Linux 已开启 SSH | 工作台 → 服务器资产；监控告警 → 活动告警 |
| 服务汇总、接口可用性 | 业务服务和承载资产；拨测另需获准的端点 | 工作台 → 业务服务；监控告警 → API 拨测 |
| 看 Kubernetes 清单和原生指标 | 已有集群、只读身份、资源指标 API | 第 3 节，Kubernetes 管理 |
| 在原生指标不可用时看备用节点指标 | Prometheus、每个节点一个 Node Exporter | 第 4 节，管理后端的环境变量 |
| 将外部告警送进平台 | Alertmanager 和签名中继，或其他支持签名的发送端 | 第 5、6 节，活动告警 → 接入连接器 |
| 把通知发出去、接入统一登录或模型 | 自有邮件、消息、身份或模型服务 | 第 7 节，系统设置 |

示例中 `ops.example.org` 是平台入口，`192.0.2.10` 是 Kubernetes API，`192.0.2.11` 是节点，`192.0.2.20` 是监控机。**这些是文档占位地址，不能直接使用。** 按现场端口和访问控制替换；示例中明文 HTTP 只用于受控私网。离线用户可在联网区按对应系统版本和架构获取组件、校验发布摘要后转入内网。

## 1. 安装平台和检查网络

在 Linux amd64 应用主机上使用 root，准备 [Python 3.11 或以上](https://www.python.org/downloads/source/)、[Docker Engine](https://docs.docker.com/engine/install/) 和 [Docker Compose 插件](https://docs.docker.com/compose/install/linux/)。从已取得的完整源码根目录执行，首次构建需要获取依赖：

```sh
uname -m
python3 --version
docker version
docker compose version
sh install.sh
```

单机使用内置数据库容器。多机模式需专属外置 [PostgreSQL 16](https://www.postgresql.org/download/linux/)，先按[多机准备](unified-setup.md#多机准备)准备空库、属主、数据库 OID 和 CA。按安装输出访问站点，使用 `admin` 和安装目录 `initial-login.txt` 中的临时口令，首次登录改密。已有站点不要重装。

**检查出站。** 源码单机默认 `isolated`，即使浏览器能打开平台，后端也可能无法连接其他主机。新装时也可在 `single` 子命令上指定 `--backend-network egress`。已安装的单机按以下步骤检查：

```sh
SITE=/opt/ops-new
sh install.sh status --home "$SITE"
sh install.sh network --home "$SITE"
sh install.sh versions --home "$SITE"
```

如需从 `isolated` 切为 `egress`，先安排维护窗口，暂停入口写入，等作业和会话结束。把 `PROJECT` 设为本站输出的完整 `project`。切换会短暂中断访问。

```sh
PROJECT='替换为实际项目名'
sh install.sh set-network --home "$SITE" --target egress --confirm "$PROJECT"
sh install.sh network --home "$SITE"
```

验收：`default_route=true`、`database_internal=true`，再检查下表所需的实际链路。`egress` 不会替代防火墙和应用目标限制。多机及旧式站点按原部署调整，不运行 `set-network`。详见[网络与旧站](source-lifecycle.md)。

| 发起端 | 接收端 | 常用端口或路径 |
| --- | --- | --- |
| 管理后端 | Linux 主机 | SSH，通常 TCP 22 |
| 管理后端 | Kubernetes API Server | 登记的 HTTPS 地址，例如 6443 |
| Prometheus | Node Exporter | 节点内部地址 `:9100/metrics` |
| 管理后端 | Prometheus | 监控机 `:9090/api/v1/query` |
| Prometheus | Alertmanager | 例如 `:9093` |
| Alertmanager | 签名中继 | 私网 `:8080/alertmanager` 或受信 HTTPS 入口 |
| 签名中继 | 平台 | `https://ops.example.org/api/v1/alert-ingest/连接器ID` |
| 管理后端 | 邮件、身份、模型或通知接收端 | 服务提供方给定的端口及协议 |

只放行所需的来源和目标，不需要开放平台数据库给监控工具。

## 2. 先接一台主机

1. 管理员确认目标主机 SSH 已开启，准备专用账号和允许读取监控数据的权限。工作台 → 服务器资产，按管理 IP 搜索防止重复，再新增，填写名称、地址、端口、账号、密码或私钥、系统类型。保存并检查连接结果。
2. 工作台 → 服务器监控，按地址定位，等待定时采集或在有权限时点“重新采集”。核对最近采集时间和 CPU、内存、分区、负载。刷新网页只读取记录。
3. 监控告警 → 活动告警 → 告警策略，选择服务器，配置阈值、持续时间、维护窗口、恢复通知，保存后重新打开核对。例如内存阈值 85%、持续 5 分钟。按现场基线调整，不必制造真实故障。
4. 需要业务视角时到工作台 → 业务服务，维护业务系统、应用和服务，绑定承载服务器。在服务监控核对归属与最后采样时间。
5. 需要接口监控时，管理员在 API 拨测 → 配置批准网段，批准目标地址所在的最小范围。创建目标，指定服务、协议、IP、端口、无副作用的健康路径和请求方法，查看历史状态及延迟。

单台没有数据先核对启用状态、网络端口和账号；全部没数据先看头像 → 平台状态中的监控调度、数据库和异常时间。**采集成功和通知投递是两项独立验收**。

## 3. Kubernetes 与原生指标

没有集群就跳过本节。准备 [kubectl](https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/)。由集群管理员提供专用只读身份、明确的 context、HTTPS API Server、内嵌 CA 和受支持的令牌或内嵌客户端证书。不要用管理员配置、外部文件路径或 exec 登录插件。

1. 后端设置 `KUBERNETES_API_ALLOWED_CIDRS=192.0.2.10/32`、`KUBERNETES_COLLECTION_WORKERS_ENABLED=true`。多个批准地址用逗号分隔，保留既有记录。域名解析出的地址都须允许，拒绝范围优先。按第 4 节“加载配置”生效。
2. 平台专用身份需要核心资源 `nodes,namespaces,pods,services,events` 和 `apps` 下 `deployments,statefulsets,daemonsets` 的 `get/list`，能够读取 `/version` 并执行自身身份和权限检查。原生指标另需 `metrics.k8s.io` 的 `nodes,pods` 读取权限。不要授予业务写入、读取 Secret 等无关权限。
3. 用平台管理员账号进入工作台 → Kubernetes 管理 → 集群接入 → 接入集群。填名称、context、kubeconfig；API Server 可留空从 context 读取。点“测试连接”，核对版本与授权，成功后 5 分钟内接入并保存。
4. 在集群总览选择集群，点“采集最新数据”。核对采集时间、节点与 Pod 数量。若清单完整但原生指标不可用，请集群管理员检查：

```sh
kubectl config current-context
kubectl get apiservice v1beta1.metrics.k8s.io
kubectl top nodes
```

若资源指标服务尚未提供，托管环境优先使用厂商插件。自建集群从 [Metrics Server 官方兼容表及发行版](https://github.com/kubernetes-sigs/metrics-server) 选择匹配集群的固定版本，下载并审阅 `components.yaml`。先确认聚合 API、Kubelet 认证和证书、组件间路由及镜像可用。已有可用提供方时不要重复部署。经批准后由集群管理员在确认过的目标上下文执行：

```sh
kubectl apply --dry-run=server -f ./components.yaml
kubectl apply -f ./components.yaml
kubectl -n kube-system rollout status deployment/metrics-server --timeout=180s
kubectl get apiservice v1beta1.metrics.k8s.io
kubectl top nodes
```

默认清单以外的命名空间、部署名按实际修改。等待首批样本。若 `Available=False`，检查 APIService 状态、证书、端口与组件就绪情况；`api_unavailable` 或 404 查指标 API 是否已注册；403 用**平台专用身份**核对权限：

```sh
kubectl --kubeconfig /path/to/readonly.yaml auth can-i list nodes.metrics.k8s.io
kubectl --kubeconfig /path/to/readonly.yaml auth can-i list pods.metrics.k8s.io
```

重测连接并重新采集，确认指标来源为 `metrics.k8s.io`、时间新鲜、覆盖全部节点。不要关闭 TLS 校验解决证书问题。参考 [Kubernetes 资源指标管道](https://kubernetes.io/docs/tasks/debug/debug-cluster/resource-metrics-pipeline/)。

## 4. Prometheus 备用节点指标

有现成 Prometheus 就从抓取配置开始核对。没有时从[官网下载](https://prometheus.io/download/)与主机架构匹配的 `node_exporter` 和 `prometheus` 归档，验证摘要、解压，按 [Node Exporter 指南](https://prometheus.io/docs/guides/node-exporter/) 和 [Prometheus 入门](https://prometheus.io/docs/prometheus/latest/getting_started/)配置专用服务用户。下方为首次前台验证；长期运行请交由现场服务管理器托管，保留持久存储和配置文件。

**节点端。** 每个 Linux 节点使用自己的 Kubernetes `InternalIP`。确认没有现有 Exporter 占用端口；仅允许监控机访问。

```sh
./node_exporter --web.listen-address=192.0.2.11:9100
```

**监控机。** 在 `prometheus.yml` 中配置抓取。已有配置只合并目标，避免重复添加同一任务：

```yaml
global:
  scrape_interval: 15s
scrape_configs:
  - job_name: node-exporter
    static_configs:
      - targets: ['192.0.2.11:9100']
```

```sh
./promtool check config prometheus.yml
./prometheus --config.file=prometheus.yml --web.listen-address=192.0.2.20:9090
```

在 Prometheus 的 Targets 中确认节点为 UP，等至少两分钟，再在查询页面逐条运行：

```promql
up{job="node-exporter"}
rate(node_cpu_seconds_total{job="node-exporter",mode="idle"}[2m])
node_memory_MemTotal_bytes{job="node-exporter"}
node_memory_MemAvailable_bytes{job="node-exporter"}
```

第一条应为 1，其余均有样本。`job` 必须是 `node-exporter`，`instance` 必须能匹配唯一节点的 `InternalIP:端口`；避免将其改为显示名称。不要把不同集群中重复的节点地址混在同一查询结果里。

**平台端。** 平台管理员登录后，在同一站点打开 `/api/v1/kubernetes/clusters?status=active&limit=100&offset=0`，核对 `items` 中目标行的 `name`、`context`、`endpoint`，取同一行的 `id`。如超过 100 条，增加 `offset`。把下例的 `CLUSTER_ID` 和 `api_server` 替换为实际 `id` 和完整 `endpoint`。多个集群合并在一个 JSON 对象中。

```dotenv
KUBERNETES_PROMETHEUS_SOURCES='{"CLUSTER_ID":{"api_server":"https://192.0.2.10:6443","url":"http://192.0.2.20:9090"}}'
```

`url` 是平台后端能访问的 Prometheus HTTP(S) **IP 根地址**。当前绑定不接受域名、用户信息、路径前缀、查询参数或跳转。不要填 Grafana 地址、`:9100/metrics` 或 `/api/v1/query`。平台自行调用查询接口。如果现有服务需要登录，提供经批准的、限制来源的专用只读查询入口，不要撤掉原服务的认证。

### 加载配置

1. 用 `sh install.sh versions --home "$SITE"` 确认源码站的完整项目名。暂停入口写入，确认后台任务和终端会话结束。先把原 `backend.env` 备份到站外受限目录，保留原属主、权限和已有密钥。
2. **源码站**在安装目录的 `backend.env` 里修改上述变量，保留其余内容，文件权限限 root 读写。不要编辑受摘要保护的 `compose.json`、`state.json`。单纯重启旧容器不会加载新环境变量。以下命令须从源码根目录以管理员身份执行，先替换两处示例：

```sh
SITE=/opt/ops-new
PROJECT='替换为实际项目名'
docker compose --env-file /dev/null -p "$PROJECT" -f "$SITE/compose.json" up -d --no-deps --no-build --pull never --force-recreate --wait --wait-timeout 180 backend &&
docker compose --env-file /dev/null -p "$PROJECT" -f "$SITE/compose.json" exec -T frontend nginx -s reload &&
sh install.sh status --home "$SITE"
```

3. **历史 Compose 站**按原部署流程从原环境文件传入同名后端变量，确认原 Compose 服务引用该变量；保留原 `--project-name`、`--env-file` 和所有 `-f` 覆盖文件，仅重建后端、重载前端代理。**集群主备站**由管理员更新原工作负载配置。两者不要直接套用上面的源码站命令。
4. 检查服务健康，再核对新采样。失败时恢复原配置文件，用同一部署流程重新加载。勿在聊天、截图或工单中发送配置全文。

**验收。** 节点清单完整、非空且原生指标完全不可用时，才启用备用来源。原生部分覆盖时不会拼接。总览应显示 Prometheus、覆盖数和采样时间。没有切换先查集群 ID 和完整端点，查询失败查路由和 TLS，无有效样本查 `job`、`instance`、时钟和最近 90 秒的样本。不要为验收主动关闭正常的原生指标。备用来源即使覆盖全部节点也不满足变更预检。

## 5. Prometheus 告警送入平台

这条路径和第 4 节的指标查询独立。数据方向是 **Prometheus 规则 → Alertmanager → 签名中继 → 平台连接器**。Alertmanager 的原生 Webhook 不生成平台动态签名，不能把平台接收地址直接填成接收器 URL。

### 5.1 创建连接器

管理员点 **监控告警 → 活动告警 → 接入连接器 → 新建连接器**。填写名称，选 Prometheus，创建并立即保管一次性密钥。打开“接入说明”，复制接收路径，加上平台对中继开放的完整 HTTPS 地址。在“接入预检”用已启用资产的实际 host 替换样例，再点“运行预检”。检查格式、资产和授权。若页面提示未配置诊断或邮件，按业务需要另行配置。预检和生成测试请求都不会替你投递一条真实告警。

### 5.2 启动项目中继

以下为同一 Docker 主机示例。假定已有专用网络 `ops-monitoring`，Alertmanager 和中继接入该网络并能按服务名互访，且中继能通过受信 HTTPS 访问平台。不要把中继端口暴露到公网。跨主机部署见[中继说明](../deploy/alert-relay/README.md)。

从仓库根目录构建；在受控目录准备一份仅供中继使用的 `relay.env`，以及一份单独生成的随机入站令牌。后者为 32 至 256 个字母、数字、下划线或连字符，例如用 `openssl rand -hex 32` 生成，**不要复用平台连接器密钥**。向两个服务分别只读挂载相同令牌内容，确保各自的容器运行账号有读取权限，尤其注意中继使用非 root 账号 `alertrelay`。

```sh
docker build -t linux-ops-alert-relay:local deploy/alert-relay
```

`/etc/ops-relay/relay.env` 示例，文件只允许部署管理员读写。用实际连接器 ID、站点地址和一次性签名密钥替换示例：

```dotenv
ALERT_RELAY_TARGET_URL=https://ops.example.org/api/v1/alert-ingest/CONNECTOR_ID
ALERT_RELAY_SECRET=REPLACE_WITH_CONNECTOR_SECRET
ALERT_RELAY_INBOUND_TOKEN_FILE=/run/secrets/alertmanager-relay-token
ALERT_RELAY_LISTEN_HOST=0.0.0.0
ALERT_RELAY_LISTEN_PORT=8080
```

```sh
docker run -d --name alert-relay --network ops-monitoring --restart unless-stopped \
  --env-file /etc/ops-relay/relay.env \
  --mount type=bind,src=/etc/ops-relay/inbound-token,dst=/run/secrets/alertmanager-relay-token,readonly \
  linux-ops-alert-relay:local
```

在同一网络的验证端检查 `http://alert-relay:8080/healthz`。返回成功只说明中继进程存活。

### 5.3 配置和验证端到端链路

从 [Prometheus 下载页](https://prometheus.io/download/)取得 Alertmanager 和 amtool。下例假设 Alertmanager 可由 Prometheus 通过 `alertmanager:9093` 访问，且令牌已在 Alertmanager 内挂到相同路径；若用主机服务，请替换服务名、端口和令牌文件路径，跨机中继入口使用 HTTPS。

**仅新建测试环境**使用下面的独立 `alertmanager.yml`，它会忽略非测试告警。已有环境只合并测试子路由和 `linux-ops` 接收器，保留现有默认接收器和路由顺序。参考[官方配置](https://prometheus.io/docs/alerting/latest/configuration/)。

```yaml
route:
  receiver: 'test-only'
  group_by: ['alertname', 'instance']
  routes:
    - receiver: linux-ops
      matchers:
        - 'alertname="OpsDeliveryTest"'
        - 'instance="192.0.2.11:9100"'
receivers:
  - name: 'test-only'
  - name: linux-ops
    webhook_configs:
      - url: http://alert-relay:8080/alertmanager
        send_resolved: true
        http_config:
          follow_redirects: false
          authorization:
            type: Bearer
            credentials_file: /run/secrets/alertmanager-relay-token
```

将下面两个顶层字段**合并**到 Prometheus 的 `prometheus.yml`，保留已有抓取任务：

```yaml
alerting:
  alertmanagers:
    - static_configs:
        - targets: ['alertmanager:9093']
rule_files:
  - ops-delivery.rules.yml
```

在同目录建立测试用 [告警规则](https://prometheus.io/docs/prometheus/latest/configuration/alerting_rules/)。只有已批准的测试节点在线才触发；该条会进入真实告警处理流程，请先确认通知路由和接收人，使用测试资产。下列地址必须同时与抓取目标、子路由、平台资产匹配。

```yaml
groups:
  - name: ops-delivery
    rules:
      - alert: OpsDeliveryTest
        expr: up{job="node-exporter",instance="192.0.2.11:9100"} == 1
        for: 1m
        labels:
          severity: low
        annotations:
          summary: "平台告警链路验收"
```

分别在对应服务环境执行检查，全部通过后用原服务管理方式加载；新装首次可用 `./alertmanager --config.file=alertmanager.yml` 前台验证。检查 Alertmanager 到中继、Prometheus 到 Alertmanager 的网络。

```sh
amtool check-config alertmanager.yml
promtool check rules ops-delivery.rules.yml
promtool check config prometheus.yml
```

1. 在 Prometheus Alerts 中等候 `firing`，再到 Alertmanager 核对该条规则。平台连接器“接收记录”应有新记录；到“外部告警研判”核对资产、标题、时间。
2. **仅测试规则**把比较条件换成 `== 0`，在测试节点持续在线时校验并重载。等待发送恢复，再核对平台原告警的恢复时间线。恢复信号不会自动关闭告警。
3. 移除测试规则及其引用和临时子路由，校验并重载。验证无误后按业务需要配置正式规则，保留原有路由。

## 6. Zabbix 与通用 Webhook

[Zabbix 官方安装](https://www.zabbix.com/download)按操作系统和数据库选对应安装步骤。已有站点不必再装 Zabbix。平台不提供一键 Zabbix 插件，需要[自定义媒介](https://www.zabbix.com/documentation/current/en/manual/config/notifications/media/webhook)或签名适配器；第 5 节中继只处理 Alertmanager 格式。

1. 在“接入连接器”创建 Zabbix 来源。适配器将 `eventid`、`name`、`severity`、`host` 和可选 `operational_data` 映射到单条 JSON。`host` 应匹配平台登记地址。
2. 需要传入“发生”和“恢复”时，从第一次起选择通用 Webhook，并由适配器映射 `source_status`；专用 Zabbix 字段映射不读取恢复状态。示例：

```json
{"external_id":"test-001","title":"测试资产内存告警","severity":"high","asset_host":"192.0.2.11","source_status":"firing"}
```

3. 在 Zabbix 媒介类型配置签名发送端，关联测试通知用户、触发动作和恢复操作。每次 `POST /api/v1/alert-ingest/连接器ID` 只发一条 UTF-8 JSON，最多 64 KiB。`X-Alert-Timestamp` 为 Unix 秒，`X-Alert-Nonce` 每次使用新值，`X-Alert-Signature` 为 `sha256=` 加 HMAC-SHA256 小写十六进制值。签名输入是时间戳、点号、nonce、点号和**原始请求正文**。按“接入说明”核对样例，签名后不可再次格式化。
4. 首次通常返回 201，重复或已关联恢复返回 200。恢复沿用同一连接器、编号和资产，将状态改为 `resolved`，重新生成时间、nonce 和签名。查接收记录和告警时间线，不用真实事故做验证。

**排错：** 中继入口 401 查独立 Bearer 文件；平台 401 查连接器密钥、原文和时钟；404 查接收路径、资产或对应原事件；409 查停用、重放或资产歧义；413 查大小；422 查字段。HTTP 202 是中继接受批次，平台预检通过不代表真实投递成功。

## 7. 可选通知、身份和模型

| 功能 | 操作与验收 |
| --- | --- |
| 邮件 | 齿轮 → 通知设置 → 邮件。填写服务商给出的 SMTP 主机、端口、SSL/TLS 或 STARTTLS、认证资料、发件人与测试收件人，启用并保存。发送测试邮件，在收件箱核对时间，再看活动告警 → 管理员通知。 |
| 消息渠道 | 通知设置 → 消息渠道，填接收方给出的 HTTPS Webhook 地址和可选认证密钥，启用、保存、测试已保存渠道。在对端核对消息，检查投递规则。此处是向外投递，不是接收告警。 |
| LDAP / AD | 认证设置中选目录服务。例：`ldaps://directory.example.org:636`、查询根 `dc=example,dc=org`、只读绑定 DN 和密码；过滤器如 `(uid={username})`，用户名和唯一属性按目录选择。`ldap://` 使用 StartTLS。测试当前配置，再保存连接。参考 [OpenLDAP](https://www.openldap.org/doc/admin26/) 和[平台证书说明](ldap-tls.md)。 |
| OIDC | 在统一身份系统登记客户端，回调地址必须与平台一致，例如 `https://ops.example.org/api/v1/auth/identity/oidc/callback`。填 HTTPS 发行方地址、Client ID、Client Secret、回调地址，测试、保存后在用户与授权中绑定。保留本地管理员，用另一浏览器验证实际权限。参考 [Keycloak](https://www.keycloak.org/documentation)。 |
| AI | 齿轮 → AI 设置 → 模型连接。按获准服务的接口填写实际地址、模型名、API Key、超时，保存并测试；进入场景与上下文，分别核对需要的助手。没有模型服务时可暂不启用。 |

验收时保存版本、时间、样本数量和脱敏错误码即可。配置文件、邮件授权码、连接器密钥和 kubeconfig 不放进交付报告或代码仓库。
