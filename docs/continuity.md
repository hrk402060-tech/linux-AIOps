# 跨集群业务迁移与隔离重建

需实际启动整套自管虚机，或对跨集群普通文件卷执行在线预复制与停写交接，使用[Linux 受控执行入口](continuity-run.md)。下文保留独立的 Kubernetes 声明生成与现场验收流程。

`scripts/continuity.py` 与同目录 `continuity_contract.py` 使用 Linux Python 3.11+ 标准库。离线执行机只接收获批清册和独立现场回执，不需要 kubeconfig、令牌、存储密钥或业务数据。工具生成 Kubernetes JSON 声明和脱敏报告，不连接集群、不执行命令、不切换流量。

| 路线 | 前提 | 首次输出 |
|---|---|---|
| `rebuild` | 在独立管理平面已有获批的 ClusterClass、基础设施和控制面提供商，支持固定默认参数、单个工作节点组和相同命名空间的类引用 | 新的 `Cluster` 声明及待核验报告 |
| `migration` | 已有独立目标集群，已核对目标 UID，具备兼容的网络、存储和 Velero | 待核验报告，不创建或修改集群 |

**范围**：新集群重建控制面、工作节点和清册内普通业务；不会复制旧集群身份、etcd 内容或未知扩展。若需要原机与全部磁盘的字节级还原，另按 [冷备介质流程](cluster-cold-recovery.md) 操作。冷备回执、工作负载就绪和业务交接各有独立证据，不能互相替代。

## 审批清册

下例为合成格式，编号、摘要和时间均需替换。由审批人独立分发完整清册原始字节的 SHA-256。所有 JSON 为 UTF-8 普通文件，单份不超过 256 KiB，禁用重复和额外字段。摘要一律小写 64 位十六进制，时间一律 UTC `Z`，可带 1 至 6 位小数。清册和每份回执应由受信方保管；同一份输入自行计算的摘要不能证明其来自审批人。

```json
{
  "mode":"rebuild",
  "cluster_id":"00000000-0000-0000-0000-000000000001",
  "cluster_revision":7,
  "batch_id":"00000000-0000-0000-0000-000000000002",
  "approved_at":"2027-01-01T01:00:00Z",
  "expires_at":"2027-01-01T06:00:00Z",
  "source_uid":"00000000-0000-0000-0000-000000000003",
  "target_uid":null,
  "version":"v1.34.2",
  "control_plane":3,
  "workers":2,
  "velero_namespace":"velero",
  "topology":{
    "name":"new-target","namespace":"approved","class_name":"stable",
    "class_uid":"00000000-0000-0000-0000-000000000005","worker_class":"ordinary"
  },
  "backup":{
    "name":"orders-nightly","uid":"00000000-0000-0000-0000-000000000006",
    "storage":"orders-media","storage_uid":"00000000-0000-0000-0000-000000000007",
    "archive_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "completed_at":"2027-01-01T00:00:00Z","expires_at":"2027-01-02T00:00:00Z",
    "items":7,"restore_items":4
  },
  "namespaces":[{
    "source":"orders","source_uid":"00000000-0000-0000-0000-000000000008","target":"restore-orders",
    "volumes":{"orders-data":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"},
    "workloads":{"deployment/orders":2},
    "read_sha256":"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
  }]
}
```

- `cluster_id`、`cluster_revision` 是管理平台登记及修订。独立批准每批 `batch_id`，禁止重用。`source_uid`、`target_uid` 采用两端同一种稳定标识（如各自 `kube-system` 命名空间 UID），与管理登记 ID 区分。迁移时 `mode` 改为 `migration`，指定明确的 `target_uid`，`topology` 改为 `null`。重建时首次目标回执固定新 UID，后续不得替换。
- 审批必须在备份完成后，审批期限不得超过备份有效期，每次重验均要求两者未过期。`items` 为备份项总数；`restore_items` 为现场核准筛选后应恢复项数。两者均须大于零。
- 允许 1 至 8 个来源与目标一对一、名称完全分离的业务空间，不用系统空间、通配符或 Velero 所在空间。仅登记普通 Deployment 和 StatefulSet 及其预期就绪副本；限 256 个可移植原生快照卷。`volumes` 按 PVC 名保存一致性窗口内的业务文件或块内容摘要，无卷时填 `{}`。`read_sha256` 是获批业务读取结果的规范化摘要，不传回原文。
- 审批前独立审查备份内容、默认身份、存储位置和网络隔离。仅允许清册内控制器、普通内部服务、无敏感内容的配置，以及清册 PVC 和关联 PV。禁止未审批对象、凭据、授权、外联服务、脚本、钩子、资源修改器、外部写入和会访问源卷的配置。如果备份不满足限制，停止交接，重新准备适用的备份。

## 分步调用

第 3 步起还须按[现场对象核验](continuity-observe.md)核对实际恢复对象、卷绑定与工作负载。仅有七步回执不足以证明实际对象与批准清册一致。两套记录的批次和摘要必须相符后，才可将核准结果发布到管理端。

所有命令只运行本地校验。每阶段指定**新的**输出目录；父目录由操作人独占。下列变量是已批准的摘要，不是访问凭据。

```bash
python3 scripts/continuity.py --manifest plan.json --manifest-sha256 "$PLAN_SHA" --output step-0
```

`rebuild` 的 `step-0/cluster.json` 使用 `cluster.x-k8s.io/v1beta2`、`classRef`、显式控制面副本和名为 `primary` 的工作节点组。由现场执行方对照获批类 UID、版本和默认值确认同名目标不存在，用单独受批的创建流程交给管理平面。目标尚未就绪时不进入下一阶段。`migration` 跳过建集群。

独立核对目标、备份后，逐份追加 `--receipt 文件 摘要`，每次从第 1 份开始重验完整前缀。例如第 2 步：

```bash
python3 scripts/continuity.py --manifest plan.json --manifest-sha256 "$PLAN_SHA" \
  --receipt target.json "$TARGET_SHA" --receipt backup.json "$BACKUP_SHA" --output step-2
```

仅前两步全部有效且尚未提交第三步时生成 `restore.json`。目标须预建独立、隔离、空业务空间；由现场执行方在目标确认实际 UID、名称、存储、备份内容和无冲突状态，再以独立审批的创建流程交给 Velero。注解用于对照，不是 Kubernetes 自动强制的身份校验。只允许创建一次，不能更新已有 Restore。`existingResourcePolicy=none`，无命令、钩子或资源修改器。零卷关闭集群资源与卷恢复；含卷时集群级对象仅允许获批关联 PV，必须核实所有 PV 均在清册内并且目标卷独立。

## 七步现场回执

每份回执只含 `key`、`manifest_sha256`、`previous_sha256`、`checked_at`、`source_uid`、`target_uid` 和 `facts`。第一份 `previous_sha256` 等于清册摘要，此后填写前一份完整回执的字节摘要。时间不得早于审批或前一步，也不得晚于当前时间。使用两端实际集群 UID，全部步骤一致。由现场独立核验方签收下列事实，禁止直接把示例或预期值当成实测数据。

| `key` | `facts` 的完整字段和要求 |
|---|---|
| `target` | `version`、`control_plane_ready`、`workers_ready`、`etcd_healthy` 分别匹配版本、控制面、工作节点、健康 etcd 成员数（同控制面数）；`api_ready`、`isolated`、`targets_empty`、`no_conflicts` 均为 true；`target_namespaces` 为所有目标名到实际 UID 的映射。`class_uid` 和 `cluster_sha256` 是实际类 UID 和已核对的 `cluster.json` 字节摘要，已有目标的这两项均为 null。 |
| `backup` | `backup` 为从实测还原的清册同名对象，`archive_sha256` 为独立复读摘要；`import_uid` 和 `target_storage_uid` 是目标侧实际导入的 Backup 和只读存储 UID，与源不同。`source_namespaces` 为全部来源名到源 UID 的映射。`phase` 为 `Completed`，`snapshot_count` 与清册卷总数相等。`read_only`、`available`、`consistent`、`volumes_portable` 均为 true。`warnings`、`errors`、`hooks`、`identity_resources`、`unapproved_resources` 均为数字 0。 |
| `restore` | `restore_uid`、`restore_sha256` 为新任务 UID 和已核对的 `restore.json` 字节摘要；`import_uid`、`target_storage_uid` 沿用前一步；`phase` 为 `Completed`，`items`、`total` 均匹配 `restore_items`，`warnings`、`errors`、`skipped`、`overwritten` 为 0，`source_preserved` 为 true。 |
| `volumes` | `restore_uid` 匹配恢复任务；`independent_storage` 为 true；`bound` 为每个目标空间名到已绑定卷内容摘要映射的对象，逐项对应清册 `volumes`，无卷空间仍须出现且值为 `{}`。 |
| `workloads` | `restore_uid` 匹配；`all_available` 为 true；`ready` 为每个目标空间名到实际就绪副本映射的对象，对应各自 `workloads`。 |
| `read_write` | `checks` 按目标空间名逐一登记，每项对象包含 `read_sha256`、`written_sha256`、`read_back_sha256`、`cleaned`。首项与清册读取摘要相符，写入和回读摘要相同且不同于原读取值；独立测试对象已清理，`cleaned` 为 true。 |
| `handover` | `ticket_id` 是获批交接单 UUID。`approved`、`cutover_complete`、`source_preserved`、`rollback_ready`、`single_writer`、`reconciled`、`business_accepted` 均为 true。现场完成停写、增量核对或最终一致性检查、单写切换、业务验收并保留原环境后才签发。 |

退出码 `3` 为有效的部分进度，`0` 才表示本路线七步回执均通过校验；`1` 为拒绝或文件错误，`2` 为参数错误。验收失败保留源和既有证据，隔离候选并停止交接，按独立审批的回退流程处理已产生的写入，不用旧备份直接覆盖。若批次、目标或清册有变，重新审批并从第一步开始。

执行成功时标准输出给出 `report_sha256` 及当步生成的声明摘要。经独立比对后，向只读管理目录 `KUBERNETES_BACKUP_ROOT/<cluster_id>/.continuity/<mode>/` 发布 `report.json`、`report.sha256` 和 `manifest.sha256`，每个摘要文件只有对应的 64 位摘要。原清册、声明和逐步回执不上传。报告只说明该批次的历史验收记录，不能替代实时健康检查。两条路线各自完成后，管理端才显示整体已核验。

可在 `backend/tests/test_continuity.py` 查看合成字段示例。契约来源：[Cluster API v1beta2 类型定义](https://github.com/kubernetes-sigs/cluster-api/blob/main/api/core/v1beta2/cluster_types.go)、[Velero Restore 说明](https://velero.io/docs/v1.18/restore-reference/)、[Velero Restore v1 定义](https://github.com/vmware-tanzu/velero/blob/main/pkg/apis/velero/v1/restore_types.go)。现场先核实已安装版本、CRD 和提供商支持这些字段及操作；本工具不探测现场，也不自动安装控制器。
