# 原生 Helm Chart 管理

入口：**Kubernetes 管理 → 变更工单 → 选择集群 → Helm Chart 管理**。本入口使用 Helm 3 CLI，不要求安装 Flux。已有 Flux 发布继续走 [Flux 生命周期](helm-lifecycle.md)，原生入口不会按名称接管它们。数据库沿用 61 版。

## 使用步骤

1. 选择授权的命名空间和发布。页面按需读取 `helm list`、`status` 和最近 100 条 `history`。若读取失败，先重试，不能将错误当作未安装。
2. 安装或升级时选择受信 Chart 的具体版本。可用 YAML 或 JSON 对象覆盖 values（最多 32768 字符，单文档，不允许重复字段、别名）。升级使用 `--reset-values`，留空使用新包默认值，不继承上次覆盖值。不要输入凭据。回退选择历史修订；卸载不需要选择版本。
3. 点击“预检清单”，逐项核对发布、版本、修订、资源名与摘要。提交申请后，平台重新核对包、配置、发布历史和清单。加密保存输入参数，浏览器回执、工单和审计不返回 values 正文或 Helm NOTES。Helm 自身仍会将发布值和清单存入目标命名空间的 Secret，按敏感数据管理。
4. 另一位管理员在“Helm 工单”填写审核意见、批准或拒绝。申请人须在申请后 30 分钟内输入完整的 `命名空间/发布名`，再点对应的确认按钮。工单申请、审批、执行均要求集群已连接、授权已核验且完整快照新鲜、节点全部就绪。每个集群与其他变更工单共享一个执行占用。
5. 执行后核对工单及历史。安装、升级会写入工单标识，回退使用 Helm 的 `Rollback to N` 记录并生成新修订。回退只允许选择本平台已核验且原包仍获授权的历史；不会恢复数据库或持久卷。卸载删除 Helm 管理的资源和修订历史；不会清除平台审计。业务数据备份和有状态工作负载的卷保留策略须单独核对。
6. 超时、权限变化、连接中断或回执不匹配时，使用原工单“核对 Helm 状态”，不会重放命令。结果未知时保留占用。仅撤掉 `writable` 仍允许核对；请保留原目录、身份、CA 与目标绑定。无法确认时交现场运维核查 Helm 修订、清单和工单标识；不要直接清库或重复安装。

## 运维接入

缺省不开放任何发布。安装管理端、放置可执行文件或仅配置目录均不会向业务集群提交变更。先在隔离环境验证，把审核过的目录以只读方式挂入后端，例如 `/run/linux-ops/helm`。二进制应由运维持有且可执行，配置和令牌只授权后端运行用户读取。不要把凭据放在源码、前端或环境变量中。

```text
/run/linux-ops/helm/
  helm
  plans.json                  # 没有其他集群方案时为 []
  helm-charts.json
  portal-1.0.0.tgz
  helm-agent/ca.crt           # PEM
  helm-agent/token            # 仅专用 ServiceAccount 的令牌
```

现有配置项 `KUBERNETES_DELIVERY_ROOT=/run/linux-ops/helm`、`KUBERNETES_HELM_BINARY=/run/linux-ops/helm/helm`。如已使用 Flux，沿用原交付根目录及 `plans.json`，只新增独立文件。设置 `KUBERNETES_API_ALLOWED_CIDRS` 精确包含登记的 API 地址，同时遵守拒绝列表。后端临时目录须可写。配置变化按现有发布流程重建后端容器后生效。

对于已有 `/opt/platform-runtime` 只读挂载的综合站，可将核验后的工具放在 `/opt/platform-runtime/helm-v3.19.4-linux-amd64`。保留默认 `helm` 且搜索路径中没有该命令时，后端会尝试这个位置。显式配置其他路径会优先使用该路径。只提供工具不创建发布目标，也不授予执行权限。

下例只展示格式，使用保留测试地址、合成 UID 和摘要。请按现场替换 `helm-charts.json`。`id` 在本集群唯一，不能用 `requests`。每个发布单独授权，最多 64 个目标，每个目标最多 32 个版本，`writable` 省略或为 `false` 时只可读和预检。

```json
[
  {
    "id": "portal", "cluster_id": "00000000-0000-4000-8000-000000000011",
    "endpoint": "https://192.0.2.20:6443", "identity": "helm-agent",
    "namespace": "payments", "namespace_uid": "00000000-0000-4000-8000-000000000012",
    "release": "portal", "chart": "portal", "writable": false,
    "versions": [
      { "version": "1.0.0", "file": "portal-1.0.0.tgz",
        "digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111" },
      { "version": "2.0.0", "url": "https://charts.example.invalid/portal-2.0.0.tgz",
        "digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222" }
    ]
  }
]
```

1. `endpoint` 必须匹配已登记的固定 HTTPS IP 和端口，CA 须能验证该 IP。专用身份应为 `system:serviceaccount:payments:linux-ops-helm-agent`，允许 SelfSubjectReview、API 发现、读取指定命名空间以核对 UID 和活动状态，以及命名空间内 Helm Secret 和对应资源的最少权限。Helm 默认使用 Secret 驱动，需隔离各应用命名空间，避免其他主体编辑或替换发布和修订。不能授权集群管理员。外部操作者并发修改不受平台事务锁保护。
2. 只填 `file` 或 `url` 之一。`file` 是受信根目录中的单个 `.tgz` 文件名；`url` 是固定的 HTTPS 包地址，不允许用户信息、查询参数、重定向或第三方凭据；隔离站点用本地文件。两个来源均以 `sha256sum` 校验原始包，最多 32 MiB，包内名称和版本也须匹配。先完成来源审核，将依赖一起打包。不要将用户可上传的路径设为受信目录。
3. 允许配置 ConfigMap、内部 ClusterIP Service、Deployment、StatefulSet、DaemonSet、Job、CronJob、Ingress、PodDisruptionBudget。只允许目标空间，禁止 Secret、CRD、RBAC、保留删除资源和业务钩子。Pod 模板必须明确 `automountServiceAccountToken: false`，不能使用专用服务账号、特权容器、主机环境或密钥卷；卷仅限 emptyDir、ConfigMap、PVC。命名空间仍须执行工作负载准入和网络隔离策略。每次最多 64 个 YAML 文档，清单和命令回执各不超过 2 MiB。
4. 模板应确定性渲染。安装和升级的后置渲染器会对比预检清单与实际提交前的内容，动态时间、随机值、依赖真实集群发现或修订号的模板可能被拒绝。命令不执行钩子，不创建命名空间，不自动替换、重试、补偿或下载依赖。单次 Helm 等待参数为 25 秒；较长的变更需由运维按原工单检查。

## API 与验证

管理员会话，前缀 `/api/v1/kubernetes/clusters/{cluster_id}/helm-native`：

| 方法及路径 | 用途 |
| --- | --- |
| GET 根路径、GET `/{target_id}` | 读取授权目标、状态和历史 |
| POST `/preview` | 传 `target`、`expected_revision`、`mode`；安装/升级附 `version` 和可选 `values` 字符串；回退附 `revision` |
| POST `/requests` | 同预检，加 `preview`（预检 digest）、UUID `request_id`、`reason` |
| GET `/requests?offset=0&limit=10` | 读取工单，单页最多 30 项 |
| POST `/requests/{id}/review` | `decision` 为 `approve` 或 `reject`，附 `reason` |
| POST `/requests/{id}/execute` | `confirmation` 须为 `namespace/release` |
| POST `/requests/{id}/reconcile` | 传 `{}`，仅核对，不重发 |

离线验证基准为 Helm `v3.19.4+g7cfb6e4`（Linux amd64）。官方包 `helm-v3.19.4-linux-amd64.tar.gz` 的 SHA-256 为 `759c656fbd9c11e6a47784ecbeac6ad1eb16a9e76d202e51163ab78504848862`，解包后的 `helm` 为 `ea22096683b9b61005584501e36168a1eadc5b6883a89df299f5a55e4e2dd283`。应保留随包许可证。示例命令在断网 Linux 容器中的 `backend` 目录执行：

```bash
sha256sum /helm/helm
/helm/helm version --short
PYTHONPATH=. HELM_BIN=/helm/helm python tests/helm_native_offline.py
PYTHONPATH=. HELM_BIN=/helm/helm python tests/helm_native_loopback.py
```

验证结果：本地真实 Chart 打包和模板渲染通过，后置渲染器拦截变更清单。第二个脚本仅在容器回环地址模拟 API，使用真实 Helm 对合成 ConfigMap 完成安装 `1.0.0`、升级 `2.0.0`、指定回退至修订 1（生成修订 3），值依次为 `blue / green / blue`，卸载后资源和历史清空。该实验未连接现场集群，不代表业务集群授权、准入策略或业务可用性已验收。
