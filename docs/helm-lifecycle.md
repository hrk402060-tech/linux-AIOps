# 已管理 Helm 应用的升级与回退

本说明补充 `cluster-operations.md` 中的 Flux 安装契约。管理程序升级不启用集群变更。
原有 `action: "helm"` 方案不增加字段时仍为新建，保留原审批摘要，绝不覆盖同名对象。

无需 Flux 的本地包、固定仓库包、自定义 values、原生回退和卸载，参见[原生 Helm Chart 管理](helm-native.md)。下文只说明 Flux 工单。

## 交付范围

| 项目 | 基线 `3bce6ad` | 本次 |
| --- | --- | --- |
| 固定 OCI 来源的 Helm 安装 | 已有安装、审批与回读 | 保存初装回执及已核验的版本链 |
| 已管理发布 | 没有更新或退回路径 | 同一 HelmRelease 升级至获批版本，或回退至直接前序或方案指定的已核验历史工单 |
| 无初装回执的既有发布 | 不允许接管 | 在 60 版发布修订基础上，61 版增加独立只读核验与显式纳管，禁止按名称推断所有权 |
| 预检与实际工单 | 独立入口，部分提示过时 | 双向携带集群、修订和操作；切换不提交申请 |
| 运行条件 | 依赖现场授权与可达性 | 仍需现场提供，不随应用发布自动开通 |

不自动接管同名对象。仅支持下述受信 Flux 规格。不支持任意脚本、任意 Chart URL、Values、未核验版本、跨集群迁移、删除重建或通用 `helm rollback`。回退是一次新的受控调和，生成新 Helm 修订，不回滚业务数据、CRD 或外部系统。不要把预检成功、只读纳管或审批通过当作业务执行成功。

## 前提

1. 数据库升级至 `20261231_60` 和 `20261231_61`。`kubernetes_helm_revisions`、`kubernetes_helm_adoptions` 不回填历史。仅接受已有核验链或新审批通过且全量核验成功的单条基线。
2. 集群、审批双方和操作身份仍有效，连接、授权、最新完整快照及节点就绪全部通过。原目标、集群修订、平台凭据修订、管理端、身份目录、CA、目标策略、命名空间和发布名必须保持一致。变动时拒绝沿用旧批准。
3. 由现场人员独立配置 `KUBERNETES_DELIVERY_ROOT`、只读方案目录及最小权限身份，约定见 `cluster-operations.md`。未配置时可查历史，不开放申请。只需为指定命名空间的受信 OCIRepository 提供读取、为指定 HelmRelease 提供读取和受限更新；新安装另外需要创建权限。发布继续使用 `linux-ops-helm-installer`。
4. 现场需有兼容的 Flux HelmRelease v2 与 OCIRepository v1。每个版本使用独立名称、UID 及固定摘要，保留旧来源。控制器须提供就绪状态、观测代次、实际尝试摘要、部署记录及 Chart 版本。来源和包内容须经审核，准入策略须禁止其他主体替换发布或修改、删除重建受信来源。对 HelmRelease 的原子更新不能同时锁定另一个 Kubernetes 资源。

## 已有发布的显式纳管

运维人员在受限只读方案目录单独提供 `helm-adoptions.json` 数组（最多 64 项）。其 `id` 不得与本集群任何普通方案重号。不能将纳管条目写入 `plans.json`。未配置不展示纳管选项；损坏或越界的方案不能执行。以下为格式示例，摘要、编号、地址均为合成值。

```json
[
  {
    "id": "portal-adopt", "label": "门户只读纳管", "action": "helm_adopt",
    "cluster_id": "example-cluster", "cluster_endpoint": "https://192.0.2.20:6443",
    "endpoint": "https://192.0.2.20:6443", "identity": "reader", "management_identity": "delivery",
    "namespace": "payments", "namespace_uid": "10000000-0000-4000-8000-000000000010",
    "release": "portal", "release_uid": "10000000-0000-4000-8000-000000000002",
    "generation": 8, "revision": 12, "marker": null,
    "spec_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111",
    "repository": "portal-11", "repository_uid": "10000000-0000-4000-8000-000000000003",
    "repository_generation": 4,
    "repository_spec_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222",
    "chart_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "chart_version": "1.1.0"
  }
]
```

`identity` 是独立只读核验身份，`management_identity` 为后续另行授权的既定变更身份，两者不能相同。两者须使用同一受信根、集群和策略；未配置变更身份也不会因纳管而获得权限。保持身份自查 `SelfSubjectReview`（非持久化鉴权请求）；资源请求仅 GET 指定 Namespace、HelmRelease 和 OCIRepository，不读取 Secret，不写入注解，不执行发布。不可将凭据、完整对象、命令或脚本写到受信清单或浏览器。

`spec_digest` 和 `repository_spec_digest` 由现场人员按审核过的两份完整 `spec` 计算。使用 `sha256:` 加 Python `json.dumps(spec, sort_keys=True, separators=(",", ":"), allow_nan=False)` 的 UTF-8 字节的 SHA-256 小写十六进制。`marker` 必填：`null` 表示 `linux-ops.io/operation-id` 键必须不存在；已有标记则要求明确的原 UUID。不能省略或通配。只接受平台约定的完整安装规格，包括同名发布、同命名空间、指定安装身份、10 分钟间隔、5 分钟超时、禁用钩子、跳过 CRD 及既定补偿策略。额外字段不因摘要匹配而放行。

1. 从「变更工单 → 方案类型 → Helm 只读纳管」手选方案。申请与审批均不执行纳管。另一管理员审核后，申请人点击「只读核验并纳管 → 确认核验并登记」。
2. 核验命名空间活动状态和 UID、发布身份、范围、代次、修订、实际部署记录、标记和规格，来源名称、UID、代次、固定摘要、规格、就绪及观测代次。核验结束再次检查授权、有效期、目标策略和完整快照。失败不建立基线，同一对象不可重复登记。中断应核对原工单，禁止自动重放。
3. 成功只记录当前版本。例如原修订为 12，则 12 是首条记录，父级为空，不允许直接回到 11。后续另行申请升级时，`current.operation_id` 是纳管工单编号，使用实际代次和修订；首次更新才原子核对原标记状态和资源版本并附加新工单标记，保留无关注解。升级为 13 后可经新审批回退至已核验的 12 对应来源，产生新修订 14。命名空间替换或原来源变更将阻断。

## 方案示例

以下编号、地址、版本和摘要仅为结构示例，不能用于现场。执行人只能选择预置方案，不从浏览器提交这些字段。

```json
{
  "id": "portal-upgrade-12",
  "label": "门户升级 1.2.0",
  "action": "helm",
  "mode": "upgrade",
  "cluster_id": "example-cluster",
  "cluster_endpoint": "https://192.0.2.20:6443",
  "endpoint": "https://192.0.2.20:6443",
  "identity": "delivery",
  "namespace": "payments",
  "release": "portal",
  "current": {
    "operation_id": "10000000-0000-4000-8000-000000000001",
    "release_uid": "10000000-0000-4000-8000-000000000002",
    "generation": 1,
    "revision": 1,
    "repository": "portal-11",
    "repository_uid": "10000000-0000-4000-8000-000000000003",
    "chart_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "chart_version": "1.1.0"
  },
  "repository": "portal-12",
  "repository_uid": "10000000-0000-4000-8000-000000000004",
  "chart_digest": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "chart_version": "1.2.0"
}
```

- 初装省略 `mode` 和 `current`。只有初装返回的服务端 UID 能作为新发布的身份起点。
- `upgrade` 使用当前最新核验工单及其 UID、代次、修订、来源名称与 UID、摘要和版本。两个版本必须是正式三段版本号，目标严格更高。工单显示变更前后摘要，受信方案变更需重新申请。
- `rollback` 另建方案、另走申请和审批。`current` 必须描述最近已核验的发布。省略 `rollback_operation_id` 时仍只允许直接上一条已核验的历史，已有方案的审批摘要保持不变。

## 指定历史工单回退

例如版本 A、B、C 分别对应修订 1、2、3。C 回退到 A 时，在受信 `plans.json` 中单独配置一个方案。`current.operation_id` 为 C 的工单，顶层 `rollback_operation_id` 为 A 的工单，外层四个来源字段必须完全匹配 A。下面是相对上例需要更换的字段，其他集群、身份、命名空间和发布字段沿用原值。

```json
{
  "id": "portal-revert-to-11",
  "label": "门户回退至已核验的 1.1.0",
  "mode": "rollback",
  "rollback_operation_id": "10000000-0000-4000-8000-000000000001",
  "current": {
    "operation_id": "10000000-0000-4000-8000-000000000005",
    "release_uid": "10000000-0000-4000-8000-000000000002",
    "generation": 3,
    "revision": 3,
    "repository": "portal-13",
    "repository_uid": "10000000-0000-4000-8000-000000000006",
    "chart_digest": "sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
    "chart_version": "1.3.0"
  },
  "repository": "portal-11",
  "repository_uid": "10000000-0000-4000-8000-000000000003",
  "chart_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "chart_version": "1.1.0"
}
```

1. 目标工单由服务端预置，只适用于 `rollback`，不能填 `null`、当前工单或其他应用的工单。浏览器只能选择方案，不接收任意目标工单、版本或来源。审批人应核对摘要里的当前工单、目标工单、目标修订、回退跨度和两个来源。即使版本和摘要相同，更换目标工单也须重新申请。
2. 服务端从初装或显式纳管基线检查至当前修订，要求每条记录都经双人审批、执行成功、核验通过。集群、发布 UID、命名空间、发布名和信任范围必须一致；代次、修订均逐次加一，前序工单逐条相连。孤立记录、分叉、缺口、审批失效或来源不符均阻断回退。纳管之前的版本不可选。
3. C 回到 A 只提交一次既有受限更新。控制器核验成功后生成修订 4，前序仍是 C，修订 1、2、3 全部保留。若回执不明，仅核对这张新工单。该流程不需要新增权限或迁移。

## 验收与异常

1. 从「Kubernetes 管理 → 变更预检」选择集群及操作，点击「前往变更工单」。检查目标、修订和操作筛选；列表无该目标、修订变化或无匹配时不得代选。备份登记、文件校验、隔离 Helm 演练仍与实际工单分开。
2. 手选方案并申请。另一管理员核对范围、身份及新旧摘要后批准。只有申请人能在有效期内再次明确确认执行。执行前重新读取来源与发布，核对 UID、代次、原修订、原工单、就绪状态与完整规格。
3. 一次 JSON Patch 只替换来源引用和工单标记，原子检查 UID、资源版本、代次、前序标记和完整规格。发生冲突不自动重发。写入受理后必须核对状态，确认来源、代次、修订、实际摘要、Chart 版本和部署状态，才标记成功。
4. 已提交资源写入后若超时、回执异常或重启，只能核对同一张工单。缺少初装回执不能依据同名发布认领；身份无法确认时维持待核实并保留占用，交现场运维核实，不清库、不重复执行。不能以纳管绕过尚未核实的写入。
5. 回退管理应用保留迁移脚本和历史表。已有回执时禁止数据库降级删除证据。隔离测试使用模拟控制器回执，不代表现场控制器、网络、权限或工作负载已验收。
