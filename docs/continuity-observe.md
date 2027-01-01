# 迁移和隔离重建的现场对象核验

在[七步验收](continuity.md)的第 3 至 5 步，独立核验方用 `scripts/continuity_observe.py` 交叉检查回执和目标集群的脱敏对象。第 6、7 步仍须重验全部证据。该脚本只读本地文件，只输出摘要，不查询集群、不运行外部命令，不签发回执。它和 `continuity_observe_objects.py`、`continuity.py`、`continuity_contract.py` 放在同一目录，使用 Linux Python 3.11+ 标准库。

**信任边界**：清册和回执沿用原有的独立审批链。管理员通过已有的受控导出流程取得下列最小字段，由第二位核验人对照实际对象并独立交付原始文件 SHA-256。禁止从预期结果反填对象、把示例当现场输出，或接受仅由文件提交者提供的摘要。卷的复读由存储核验人单独提供。工具能拒绝与对象不一致的回执，但无法证明伪造后再自行计算摘要的文件来自集群，也不能单凭目标快照证明源站仍保留、写入已停、业务已验收。

## 取证顺序

所有文件是无重复键的 UTF-8 JSON 对象，每份最多 256 KiB，禁止软链接。时间为 UTC `Z`，最多 6 位小数。UID 是小写标准 UUID，SHA-256 是 64 位小写十六进制。不要导出完整对象、Secret、业务内容、镜像或命令、Pod 模板、连接信息、配置正文、地址、端点、原始存储标识和凭据。现场只有完整原始对象而没有受控脱敏导出能力时，停止验收。

| 文件 | 采集窗口 | 内容 |
|---|---|---|
| `before.json` | 第 2 步签收后，Restore 启动前 | 空目标、获准额外对象和源卷标识摘要 |
| `restored.json` | Restore 完成后，第 3 步签收前 | 实际 Restore、全部已恢复对象和已绑定卷 |
| `media.json` | 第 3 步签收后，第 4 步签收前 | 卷复读结果。零卷也需空清单 |
| `ready.json` | 第 4 步签收后，第 5 步签收前 | 重新采集同样的目标对象，并附控制器状态 |

从 `before` 到 `ready`，每次都要重新读目标身份、目标空间、导入备份和只读存储。每一份对象投影都必须取全本批获准范围内的所有页；不能按 Velero 标签提前过滤、跳过缺标签对象或将失败页面当成空列表。发现条件不符、同名对象替换、钩子、非默认修改器、源卷重用、未批准资源或无法确认列表完整时停止。只允许批准的业务空间、相关 PV、指定的 Velero 对象和作为集群身份的 `kube-system` 命名空间元数据。不得扫描其他空间。

## 三次对象投影

`before`、`restored`、`ready` 顶层只有 `manifest_sha256`、`checked_at`、`namespaces`、`backup`、`storage`、`restore`、`metadata`、`items`。`before` 额外有 `extras` 和 `source_volume_ids`。其中 `metadata` 是导出器合并完所有列表页后的分页状态 `{"continue":"","remainingItemCount":0}`，部分结果一律拒绝。

每个对象保留 `apiVersion`、`kind` 和 `metadata`。元数据仅保留 `name`、`uid`、`deletionTimestamp`（原字段不存在时为 `null`），命名空间内对象另带 `namespace`。以下另列需包含的字段；所有对象均不得处于删除中。

| 投影字段 | 对象和保留字段 |
|---|---|
| `namespaces` | `v1`、`Namespace` 数组，仅为 `kube-system` 和所有目标空间，保留 `status.phase=Active`。前者 UID 必须等于目标集群 UID，后者逐项匹配第 1 步回执。只适用于双方以 `kube-system` UID 表示集群身份的批次。 |
| `backup` | `velero.io/v1`、`Backup`。`spec` 仅有 `storageLocation`、`includedNamespaces`（清册顺序）、`snapshotVolumes`。`status` 仅有 `phase`、`completionTimestamp`、`expiration`、`warnings`、`errors`、`volumeSnapshotsAttempted`、`volumeSnapshotsCompleted`、`progress.{itemsBackedUp,totalItems}`。核对导入 UID、名称、来源空间、备份总数、原生快照卷数和有效期。 |
| `storage` | `velero.io/v1`、`BackupStorageLocation`。保留 `spec.accessMode=ReadOnly`、`status.phase=Available`，名称等于清册 `backup.storage`，UID 等于导入回执的 `target_storage_uid`。 |
| `restore` | 恢复前为 `null`。恢复后须为 `velero.io/v1`、`Restore`，元数据另保留 5 条 `continuity.workposition.io/` 注解。`spec` 必须逐项匹配获批的 `restore.json`，包含资源范围、映射、卷恢复开关和不覆盖策略，禁止删除有实质影响的附加配置来通过校验。`status` 仅含 `phase`、`startTimestamp`、`completionTimestamp`、`warnings`、`errors`、`progress.{itemsRestored,totalItems}`。 |

Velero v1.18.0 还接受一种实际持久化格式：`itemOperationTimeout=4h0m0s`，且 `excludedResources` 原序列后依次附加 `nodes`、`backups.velero.io`、`restores.velero.io`、`resticrepositories.velero.io`、`csinodes.storage.k8s.io`、`volumeattachments.storage.k8s.io`、`backuprepositories.velero.io`。只能完整匹配这一组合，不能删改原始声明。Velero 可能需要向 `restores/` 写入结果。目标 `BackupStorageLocation` 仍须 `ReadOnly`，源备份禁止覆盖；单独允许结果前缀写入，或使用已验摘要的独立目标副本与隔离的结果存储权限。上传失败或 `PartiallyFailed` 均须停止。

只有在提供商版本明确定义省略字段表示零时，导出器才可将省略的告警、错误、快照数或 `unavailableReplicas` 归一为整数 `0`。禁止假设缺失的进度或就绪数为预期值。Restore 必须为 `Completed`，无告警、无错误；已恢复数、总数、实际对象数和清册 `restore_items` 必须完全相等。若提供商按不同口径统计，停止此路线，不修订实测数。

`before.items=[]`，以下为 `before` 两个附加字段的合成格式。`extras` 按来源空间登记从获批归档索引独立取得的所有 `service/名称` 和 `configmap/名称`。`source_volume_ids` 按来源空间、PVC 名登记源物理卷身份摘要。所有空间都要出现，无附加项用 `[]`，无卷用 `{}`。

```json
{
  "extras": {"orders": ["service/internal"]},
  "source_volume_ids": {"orders": {"orders-data": "dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd"}}
}
```

## 恢复对象和卷复读

`restored.items` 和 `ready.items` 包含本批全部对象，顺序可变。每个对象的 `metadata.labels` 只投影 `velero.io/backup-name`、`velero.io/restore-name`。两个值必须分别匹配备份和 Restore 名。仅允许下表列出的类型，名称依照清册命名规则。UID 全局唯一。两次观测间身份、代次、标签、绑定和投影后的规格都必须不变。

| 类型 | 须额外保留的字段 |
|---|---|
| `v1/Service` | 仅 `spec.type=ClusterIP`。现场另审查没有外部地址、外联配置。 |
| `v1/ConfigMap` | 只有公共元数据，不收录内容。 |
| `v1/PersistentVolumeClaim` | `spec.volumeName`、`status.phase=Bound`。 |
| `v1/PersistentVolume` | 不带 `metadata.namespace`。`spec.claimRef` 仅含 `namespace`、`name`、`uid`，须反向指向同一 PVC。`spec.volume_id_sha256` 为脱敏投影字段，`status.phase=Bound`。 |
| `apps/v1` 的 `Deployment`、`StatefulSet` | `metadata.generation`、`spec.replicas`。仅 `ready` 加入 `status`，保留 `observedGeneration`、`replicas`、`updatedReplicas`、`readyReplicas`、`availableReplicas`。Deployment 另需 `unavailableReplicas=0`；StatefulSet 另需 `currentReplicas`、`currentRevision`、`updateRevision`。实际代次须追平规格，所有正向副本数都须和清册相等，两个修订必须一致。 |

`volume_id_sha256` 和 `source_volume_ids` 按同一规则计算：由存储方把能唯一指向底层卷的稳定规范标识按 UTF-8 编码、不加换行后取 SHA-256。源端和目标端必须采用相同的物理身份域，不能用集群 UID、PV 名、PVC 名、挂载路径或别名作区分。所有卷标识摘要必须互异；不能建立可比较身份时停止。`content_sha256` 来自核验人在隔离目标对实际卷的独立复读，范围、规范化方法和一致性窗口与获批清册相同，绝不能从清册抄录。

`media.json` 格式如下。`items` 每卷一个元素，无卷时传 `[]`，不得遗漏或重复。文件与其他证据分别固定摘要。

```json
{
  "manifest_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "source_uid": "00000000-0000-0000-0000-000000000003",
  "target_uid": "00000000-0000-0000-0000-000000000004",
  "restore_uid": "00000000-0000-0000-0000-000000000012",
  "checked_at": "2027-01-01T02:15:00Z",
  "items": [{
    "namespace": "restore-orders",
    "namespace_uid": "00000000-0000-0000-0000-000000000009",
    "pvc": "orders-data",
    "pvc_uid": "00000000-0000-0000-0000-000000000022",
    "pv_uid": "00000000-0000-0000-0000-000000000023",
    "volume_id_sha256": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
    "content_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  }]
}
```

## 本地执行

前两步先按原流程签收，妥善区分第 2 步生成的 `restore.json` 声明与第 3 步 `restore-receipt.json` 回执。以下为第 5 步命令：

```bash
python3 -B scripts/continuity_observe.py --manifest plan.json --manifest-sha256 "$PLAN_SHA" \
  --receipt target.json "$TARGET_SHA" --receipt backup.json "$BACKUP_SHA" \
  --receipt restore-receipt.json "$RESTORE_SHA" --receipt volumes.json "$VOLUMES_SHA" \
  --receipt workloads.json "$WORKLOADS_SHA" \
  --before before.json "$BEFORE_SHA" --restored restored.json "$RESTORED_SHA" \
  --media media.json "$MEDIA_SHA" --ready ready.json "$READY_SHA"
```

第 3 步只传前 3 份回执及 `--before`、`--restored`。第 4 步增加卷回执和 `--media`。第 6、7 步依次追加业务读写和交接回执，四份对象证据仍须全部传入。每次从头重验清册和回执链，只能使用同一批已核准文件和外部固定摘要。

退出码 `3` 表示当前前缀通过，`0` 表示七步回执和第 3 至 5 步证据通过，`1` 表示拒绝文件或核对失败，`2` 表示命令行参数错误。存档标准输出的 `manifest_sha256`、`last_receipt_sha256`、`receipt_count`、`evidence_sha256`、`observed_steps`，逐项与审批人持有的摘要比对。失败时保留源和证据，停止交接，按输出阶段复核。原 `continuity.py` 仅校验回执；发布前还须用本入口对同一七份回执和证据校验通过。`observed_steps` 仅含已核对的 `restore`、`volumes`、`workloads`，不声称检查了其他步骤的实际行为。
