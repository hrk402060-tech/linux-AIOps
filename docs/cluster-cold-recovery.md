# Kubernetes 冷备归档与隔离介质还原

具备隔离 libvirt/KVM 和完整 raw 磁盘时，可用[整集群一键恢复](continuity-run.md)从本文的原始归档直接启动并核验候选。下文的 `restore` 仅还原介质。

入口：Kubernetes 管理 → 变更预检 → 选择集群 → 备份预检或恢复预检 → 整集群冷备。此区域展示运维方交付的最近一份脱敏回执，不能在网页上操作生产节点。未设置时显示“未配置”，旧修订或摘要不符显示“报告无效”。

页面中独立的重建与迁移进度来自 [连续性工具](continuity.md) 的已核验回执。介质还原不等价于控制面就绪或业务交接完成。

## 适用范围

用于已取得一致性冷副本的自管集群。运维方在受控环境中准备每个节点的全部磁盘，包括控制面、etcd 与工作节点，以及独立导出的持久卷。工具只处理普通文件，把整套镜像归档、重新读取验证并还原到全新目录。归档保留原始字节，不额外加密；源、归档和隔离目标必须由现场方保存在受控加密存储中。管理服务器只接收回执和核准摘要。

现场方先按虚拟化平台或存储厂商流程确认同一停写窗口、节点及存储清单、完整磁盘链与可恢复的机器定义。不要直接复制运行中的磁盘，不得在在线设备就地还原。工具不会停机、读取块设备、挂载或启动系统。没有完整镜像或存储方没有提供一致性证据时，不能据此宣称整集群灾备已经完成。

## 独立清册

在离线执行机准备 UTF-8 的 `inventory.json`。示例仅表示格式，实际编号、字节数和摘要必须来自经独立核准的导出清册。清册自身的 SHA-256 由复核人通过独立渠道交给执行人。不要从待还原的归档内临时生成信任依据。

```json
{
  "schema": 1,
  "cluster_id": "11111111-1111-4111-8111-111111111111",
  "cluster_revision": 1,
  "bundle_id": "22222222-2222-4222-8222-222222222222",
  "state": "offline",
  "nodes": [
    {"id": "cp", "control_plane": true, "etcd": true, "disks": ["cp-system"]}
  ],
  "volumes": ["orders"],
  "media": [
    {"id": "cp-system", "size": 16777216, "sha256": "替换为实际文件的64位小写十六进制摘要"},
    {"id": "orders", "size": 16777216, "sha256": "替换为实际文件的64位小写十六进制摘要"}
  ]
}
```

`cluster_id` 与 `cluster_revision` 对应平台集群及当前修订。每次导出用新的 `bundle_id`。每个节点必须有磁盘，至少有一个控制面和一个 etcd 成员，可以同机。无独立卷时明确填写空数组，卷已包含在节点盘内时不要重复计数。节点 ID、介质 ID 使用小写字母、数字和短横线。源目录只放清册列出的 `<id>.img`，不放清册、链接或其他文件。单份清册上限 1 MiB，最多 1,024 个节点及 4,096 份介质。

## 操作与核对

在独立 Linux 运维环境（项目 Python 3.12 和后端依赖）从 `backend` 目录运行。下面的 `APPROVED_DIGEST` 是复核人提供的清册摘要。三个存储根由运维方预先隔离，确保目录受限、空间足够。保留归档和恢复各自原始输出。

```bash
python -m src.services.kubernetes_cold_media archive /export/media --inventory /review/inventory.json --approved-sha256 "$APPROVED_DIGEST" --destination /vault/batch-01
python -m src.services.kubernetes_cold_media verify /vault/batch-01 --approved-sha256 "$APPROVED_DIGEST"
python -m src.services.kubernetes_cold_media restore /vault/batch-01 --approved-sha256 "$APPROVED_DIGEST" --destination /isolation/drill-01
python -m src.services.kubernetes_cold_media verify /isolation/drill-01 --approved-sha256 "$APPROVED_DIGEST"
```

成功返回 0。归档和恢复先核实源，独占新目录并对写入结果再次逐字节计算摘要。全部通过后才发布 `report.json`。非零退出、没有回执或校验失败均不得交付。中途失败的输出保留待核实，不允许在相同目标继续写入。修正原因后选用新目录。还原只能以原始归档为源，禁止将演练输出作为下一批的归档。

## 发布回执

运维方独立比对输出的批次、时间、节点、卷和总字节数，复核成功后把 `report.json` 与独立的 `inventory.sha256` 两个小文件放在受信目录。`inventory.sha256` 仅含核准的 64 位摘要。以只读挂载向管理服务发布为 `KUBERNETES_BACKUP_ROOT/<cluster_id>/.cold-recovery/`，默认根为 `/var/lib/linux-ops/kubernetes-backups`。禁止给普通用户写权限；只更新当前批次，原始证据独立留存。应用核实集群、修订、时间顺序、摘要和计数关系，目录的发布权限是回执的信任来源，管理程序不直接核实线下镜像。

完成隔离介质还原后，需在阻断生产回连的隔离环境按发行版及备份平台规程恢复机器定义与磁盘，核实 etcd 成员和多数派、控制面、节点就绪、卷挂载与内容、工作负载健康及业务读写。只有上述独立验收全部完成，才可报告业务恢复。此流程不包含平台 PostgreSQL/MySQL 原生容灾。
