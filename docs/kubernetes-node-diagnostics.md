# Kubernetes 节点只读诊断

入口：监控告警 → 活动告警 → 只读诊断授权。集群总览与诊断使用各自的授权，旧的命名空间授权不会自动增加节点读取权限。

1. 管理员选 Kubernetes 及映射到 API Server IP 的启用资产。使用专用 ServiceAccount、匹配 IP 的 HTTPS 地址、受信 CA 和覆盖授权有效期的短期 Token。
2. 在集群侧仅授权点名读取节点。示例为独立 ClusterRole 的规则片段，将示例节点替换为实际名称，用独立的 ClusterRoleBinding 绑定到上述身份。无需节点列表、代理、日志、Secret 或写入权限。

```yaml
rules:
  - apiGroups: [""]
    resources: ["nodes"]
    resourceNames: ["east-1.lab", "east-2.lab"]
    verbs: ["get"]
```

3. 在“允许采集的证据”勾选“节点就绪与压力”，输入 1 到 4 个节点名，英文逗号分隔。仅选节点时不需要命名空间；Pod、工作负载、事件仍需显式指定命名空间。核对 RBAC、有效期、原因和资产名称后保存。续期核验原范围内的每个节点，任一失败则保留原凭据。
4. 在关联告警发起只读诊断，查看尝试详情。只读 `GET /api/v1/nodes/{name}`，核对响应种类及名称，保留 Ready、内存、磁盘、PID 压力、网络不可用和禁止调度标记，不保留地址、标签、消息和原始对象。采集完成代表证据获取成功，节点是否健康应以实际条件为准。

授权请求沿用 `POST /api/v1/diagnostic-grants`，动作 `kubernetes.nodes` 必须同时提供 `node_names` 数组。只有节点时 `namespaces` 为 `[]`。403 核对授权绑定与节点名；404 核对登记是否仍有效；只取得部分结果时保留已验证证据，未取得的节点不得判为健康。
