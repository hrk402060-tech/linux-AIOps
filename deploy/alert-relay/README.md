# Alertmanager 签名中继

平台告警接收接口要求每个请求带动态 HMAC。Alertmanager 原生 webhook 不生成该签名，因此中继逐条拆分批量告警，再转发到平台的 `alert-ingest` 地址。

设置以下服务端变量：

```text
ALERT_RELAY_TARGET_URL=http://backend:8000/api/v1/alert-ingest/<connector-id>
ALERT_RELAY_SECRET=<连接器创建后只显示一次的密钥>
ALERT_RELAY_INBOUND_TOKEN_FILE=/run/secrets/alertmanager-relay-token
ALERT_RELAY_LISTEN_HOST=0.0.0.0
ALERT_RELAY_LISTEN_PORT=8080
```

为 Alertmanager 单独生成随机入站令牌，例如用 `openssl rand -hex 32`。将同一令牌文件分别只读挂载到 Alertmanager 与中继，并仅让各自的容器运行用户可读。文件只含 32 至 256 个字母、数字、下划线或连字符，允许结尾换行。入站令牌与平台 HMAC 密钥必须不同，缺失或无效时中继拒绝启动。轮换时同步更新两端文件并重启中继，然后验证 Alertmanager 投递。

同一私有 Docker 网络内的接收器示例，合并到现有 `receivers`：

```yaml
receivers:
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

共享私有 Docker 网络时不发布中继端口。跨主机由受信的 HTTPS 反向代理暴露该路径，保留 TLS 证书校验，并在入口限制 Alertmanager 来源地址。缺少或错误的 Bearer 凭据返回 HTTP 401。

中继保留 `fingerprint`、`instance`、labels 和 annotations，并逐条转发 `firing` 与 `resolved` 事件。平台会把恢复事件记录为源恢复信号，仍要求人工验证后关闭告警。

平台超时、限流或暂不可用时，中继返回 HTTP 503，由 Alertmanager 重投该批次。平台按连接器和告警指纹处理重复事件。同批次单条告警被永久拒绝时，中继继续转发其余告警，并返回 HTTP 422 和成功、拒绝数量。检查平台的接收记录可定位拒绝原因。

首次上线使用单独的告警路由，精确匹配已选定的节点规则及资产 `instance`，按 `[alertname, instance]` 分组，验证配置及实际投递后再扩大范围。仅有 Pod、Namespace 或节点名的告警需要单独核对资产映射。回退时移除新增的子路由并重新加载 Alertmanager 配置。

容器只需要访问平台告警接收地址，不挂载 Docker socket，不读取 SSH 或 Kubernetes 凭据。连接器密钥只放在服务端环境变量或密钥管理器中。
