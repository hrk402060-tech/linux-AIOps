# Kubernetes 整集群恢复和在线多卷迁移

入口：Kubernetes 管理 → 变更预检 → 备份或恢复预检 → 整集群冷备 → 整集群一键恢复与在线多卷迁移。页面可复制命令。执行、凭据、镜像和原始作业记录留在受控的 Linux 运维机。网页原有介质与七步回执独立核验。

| 清册 `mode` | 执行效果 | 完成标志 |
|---|---|---|
| `cluster` | 从原始归档恢复全部节点与附盘，启动新的隔离 libvirt 集群，检查 etcd、API、节点、指定 PVC 和 Deployment | `isolated_ready`，仍处于隔离网 |
| `volumes` | 在线预复制 2–16 个普通文件卷，停源，增量追平，复读全部卷，再启目标 Deployment | `target_ready`，源副本为 0、目标 1 且就绪 |
| `takeover` | [自动接管](continuity-takeover.md)：主站持续故障后，复查恢复回执与检查点，冻结旧站、切换本地业务入口并核准新写者 | `takeover_ready`，仅适用于已接入独立写入栅栏的业务 |
| `atomic` | [不停机迁移](continuity-atomic.md)：同一事务目录下的 2–16 个协作式对象卷，镜像新增写入并整组切换 | `atomic_ready`，客户端继续读写 |
| `cycle` | [HAProxy 接管与回切](continuity-cycle.md)：协作业务增量日志追平、故障换路、反向同步、核验回切 | `returned`，入口与写入授权均回到主站 |
| `mirror` | [运行中虚机磁盘迁移](continuity-mirror.md)：QEMU 驱动在线迁移普通文件、数据库和裸块盘所在的完整虚拟磁盘 | `mirror_ready`，当前映射与启动清单已核对 |

## 一次执行

在 Linux、Python 3.12 项目环境的仓库根目录运行。六个模式共用一套参数。命令中的 `$PLAN` 为受控清册路径，`$PLAN_SHA` 为复核人独立签收的清册原始字节 SHA-256，`$BATCH_ID` 为这次批准的批次 UUID。下列示例只示意结构，时间、摘要、身份、路径和容量必须由现场方独立核准，不能用待验对象本身代替信任依据。显式附加 `--expect-mode` 和上表的 `mode` 可阻断误选其他清册。

```bash
python3 -B scripts/continuity_run.py check --manifest "$PLAN" --manifest-sha256 "$PLAN_SHA"
python3 -B scripts/continuity_run.py run --manifest "$PLAN" --manifest-sha256 "$PLAN_SHA" --confirm "$BATCH_ID"
```

`check` 不创建目录、启动虚机、停写或写入卷。`run` 再做所有预检并继续执行，仅允许全新批次目录。演练也有真实写入，必须使用隔离的合成源和独立目标。退出码 0 表示对应操作成功，1 表示拒绝或操作失败，2 表示命令格式错误。预检只能证明当时可读、配置与身份符合清册，不证明设备可启动或具有实际写权限。

清册为 ≤256 KiB 的 UTF-8 JSON 普通文件，无重复键、无附加字段。时间为 UTC `Z`；`approved_at` 至 `expires_at` 覆盖整个执行窗口，`timeout_seconds` 为单次就绪等待秒数，1–3600。所有摘要为 64 位小写十六进制。`cluster_id` 和 `cluster_revision` 是平台的来源集群登记及修订；`cluster_uid` 是实际 `kube-system` 命名空间的 UID。`output` 为绝对路径，最后一级必须是本批次 UUID，父目录已存在、由操作人独占，禁止组或其他用户写入。运维方统一管理批次和执行机，禁止在另一目录或主机重放同批。

## 整集群一键恢复

使用[冷备介质流程](cluster-cold-recovery.md)生成同一停写窗口的原始 `archive`。执行环境安装项目后端依赖，具备 `/usr/bin/virsh`、本机 `qemu:///system` 管理权限、KVM 和足够容量。使用独立隔离主机，阻断生产回连和宿主转发。执行账户的主组为专用 QEMU 服务组，父目录允许该组遍历，系统安全策略允许访问候选镜像。不要把归档目录授权给来宾。

- 支持 x86_64 BIOS `pc`、virtio 网卡与全量 raw 磁盘、单网卡静态地址、自管 kubeadm 和本地 etcd。节点名必须与清册 `id`、Kubernetes 节点名一致。控制面和各节点证书未过期，启动所需镜像和 DNS 在隔离环境可用。源、归档和候选保存在受控加密存储中。
- 每台机器已安装并启用 QEMU Guest Agent 与 `/usr/bin/cat`；控制面具有 `/usr/bin/kubectl` 和本机 `/etc/kubernetes/admin.conf`；etcd 节点具有 `/usr/bin/etcdctl`、本机 2379 TLS 端点及 `/etc/kubernetes/pki/etcd/` 的 `ca.crt`、`healthcheck-client.crt`、`healthcheck-client.key`。探测固定命令，不读取凭据内容。
- `machines` 与清册节点一一对应，MAC 唯一且为 `52:54:00` 前缀。按清册 `disks` 后接 `extra` 的次序挂接 `vda`、`vdb` 等，每机最多 26 盘。`extra` 仅接受清册中可作为原始磁盘挂接的独立卷，每份恰好一次。禁止 qcow2、外部链、共享写卷和依赖在线存储的配置。
- `workloads` 为 `命名空间/Deployment` 到就绪副本数的映射；`claims` 为要复查的 PVC。独立卷存在时必须登记 PVC。无相应资源才填写 `{}` 或 `[]`。

```json
{
  "mode": "cluster",
  "batch_id": "00000000-0000-0000-0000-000000000001",
  "cluster_id": "00000000-0000-0000-0000-000000000002",
  "cluster_revision": 3,
  "approved_at": "2027-01-02T01:00:00Z", "expires_at": "2027-01-02T05:00:00Z",
  "timeout_seconds": 600,
  "output": "/srv/recovery/00000000-0000-0000-0000-000000000001",
  "archive": "/vault/batch-01",
  "inventory_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "cluster_uid": "00000000-0000-0000-0000-000000000009",
  "machines": {
    "cp": {"mac":"52:54:00:00:00:01","memory_mib":4096,"cpus":2,"extra":[]},
    "worker": {"mac":"52:54:00:00:00:02","memory_mib":8192,"cpus":4,"extra":["orders"]}
  },
  "workloads": {"shop/web":1}, "claims":["shop/data"]
}
```

归档逐字节校验后恢复到 `candidate/`，重新读取候选，再以 `dr-<无短横线批次>` 命名独立临时网络，全程检查无转发、无 IP 配置。每台临时虚机名称再加 `-<节点名>`。XML 保存在作业目录。检查所有控制面 `/readyz`、etcd 全部端点健康、集群 UID、所有节点 `Ready` 且 `bootID` 匹配本次来宾启动、登记 PVC `Bound` 和 Deployment 当前代次就绪。网络和来宾保持运行，关机后临时定义会消失；启动后的磁盘已改变，原始归档仍是重新恢复的来源。接入业务前另验挂载内容、应用读写和外部依赖，禁止把同身份副本直接并入原生产网。

## 在线多卷迁移

适用两个独立 Kubernetes 集群的单副本 Deployment，普通文件、2–16 对 CSI `ReadWriteMany`、`Filesystem` PVC。业务可在 Pod 正常退出时刷盘，不依赖保留权限、时间、特殊文件或文件系统快照。数据库、原始块卷、需要应用级一致性协议、其他跨机写者、共享底层存储或停写后仍有外部写入的场景不能使用本模式。

1. 在两端预置已复核的 Deployment，源就绪 1 副本，目标 0 副本，使用完整挂载，所有 PVC 都必须列入清册。核对业务和卷映射。关闭自动扩缩、GitOps 回调和外部调度，独占变更窗口；两端都不得有额外 Pod 占卷。使用存储侧独占写入控制，排除失联主机上的遗留写者。禁止强删 Pod，不能仅凭 API 对象消失认定孤立节点已停写。
2. 在专用迁移机、独立挂载命名空间内逐卷挂载，源为只读，目标读写且根目录全空。父路径不能有链接或嵌套挂载，文件系统应支持目录锁、`fsync`、`renameat2(RENAME_NOREPLACE)`、写后可见和一致复读。工具只处理源卷 `data/` 下普通文件；目录、名称、数量、大小、目标权限限制沿用[单卷文件迁移](continuity-volume.md)。应用与迁移账户需使用同一存储身份。宿主机不得有其他程序改动目标或挂载。
3. 仅配置两个受控 HTTPS 端点。各侧独立使用只读 PEM CA 和迁移账户所有的 `0600` 令牌文件，均置于业务卷外。授权读取 `kube-system` 和业务空间、指定 PVC/PV、Deployment、ReplicaSet，列出该空间 Pod 和 `autoscaling/v2` HPA，仅为指定 Deployment 授予 `patch`。接口不跟随重定向，不读取默认 kubeconfig。请求超时 15 秒，单次响应上限 8 MiB，拒绝截断列表。
4. 复制上文示例的公共字段 `batch_id` 至 `output`，更换新批次，设置 `"mode":"volumes"`，移除 `archive` 至 `claims`，添加 `source`、`target` 两个对象。以下是**一端**的结构，另一端按实际身份另填。两侧 `volumes` 按下标一一配对，第一对、第二对依次类推，不按名称排序。

```json
{
  "server":"https://source.example.invalid:6443",
  "ca":"/run/approved/source.pem",
  "ca_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "token_file":"/run/approved/source.token",
  "cluster_uid":"00000000-0000-0000-0000-000000000010",
  "namespace":"shop","namespace_uid":"00000000-0000-0000-0000-000000000011",
  "deployment":"web","deployment_uid":"00000000-0000-0000-0000-000000000012",
  "template_sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "volumes":[
    {"pvc":"orders","pvc_uid":"00000000-0000-0000-0000-000000000013",
     "pv":"pv-orders","pv_uid":"00000000-0000-0000-0000-000000000014",
     "mount":"/transfer/source-orders",
     "mount_sha256":"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
     "volume_id_sha256":"dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd"},
    {"pvc":"files","pvc_uid":"00000000-0000-0000-0000-000000000015",
     "pv":"pv-files","pv_uid":"00000000-0000-0000-0000-000000000016",
     "mount":"/transfer/source-files",
     "mount_sha256":"eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
     "volume_id_sha256":"ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"}
  ]
}
```

`ca_sha256` 为独立 CA 文件原始摘要。`volume_id_sha256` 对 `spec.csi.driver`、一个 LF、`spec.csi.volumeHandle` 拼接后的 UTF-8 字节取 SHA-256，无尾换行。`template_sha256` 取实际 API 响应 `.spec.template` 经 `continuity_contract.encode` 编码后的摘要。`mount_sha256` 在实际执行机根据 `/proc/self/mountinfo` 的设备号、文件系统根、类型和挂载来源取摘要。挂载与 PV 的对应关系须由存储管理员核实；脚本无法从 CSI 通用字段反推远端物理设备。

在项目根目录，用审批人从 Kubernetes API 独立取得的 Deployment JSON 和实际挂载点，计算待复核值；目标挂载的 `True` 改为 `False`：

```bash
PYTHONPATH=scripts python3 -B -c 'import json,sys; from continuity_contract import digest,encode; print(digest(encode(json.load(sys.stdin)["spec"]["template"])))' < /review/deployment.json
PYTHONPATH=scripts python3 -B -c 'from pathlib import Path; from continuity_live import mount_identity; print(mount_identity(Path("/transfer/source-orders"), True))'
```

源业务在线期间，工具按卷建立独占 `.incoming-<批次>`，预复制常规文件。核验挂载、双方身份及写者后，以带 UID、resourceVersion、原副本数条件的 JSON Patch 将源缩至 0。等待控制器确认、相关 Pod 全部退出，再以 1 MiB 分块逐字节比较，补齐增删改和截断。逐卷比对完整树摘要，所有候选均通过才依次发布 `data/`，再次复读所有源与目标，最后按同样条件将目标扩至 1 并确认就绪，重查源为 0。目标业务不在卷发布期间启动。停写窗口包含全量读取和摘要核验，不保证零停机；跨文件系统发布并非单次原子操作。外部流量切换、业务读写验收由现场方独立进行。

## 失败处理与证据

`events.jsonl` 每步落盘，卷下标从 0 开始。`result.json` 只在全部核验通过后独占发布，标准输出带复读对照用的 `result_sha256`。多卷结果包含每卷文件数、字节数、目录数、摘要、在线写入量和追平写入量。不得将该文件代替七步回执或应用交接审批。

| 最后阶段或异常 | 处置 |
|---|---|
| 预检、磁盘恢复、虚机启动或探测失败 | 保留原始归档，记录批次 XML 和实际 `virsh` 状态，维持隔离。按批次名称和 XML 身份复核后由运维回收临时资源。 |
| `precopy_*` 失败 | 源尚未缩容，核实源状态，隔离已有暂存文件的目标，另备空卷重新审批。 |
| `stopping_source` 至 `verifying_group` 中断 | 逐端核查 Deployment、Pod、存储写者和文件摘要。部分卷可能已发布。目标保持停写；确认无目标写入且源仍完整后，才由获批流程恢复源端。 |
| `activating_target` 或之后中断 | 目标可能已产生写入。禁止直接重试补丁或重启源端。先确认两端实际状态，保持单写，完成差异对账和增量回补后再决定切回。 |

非零退出、缺失结果、核验失败或最终状态不明均不能交接。以上 `cluster` 和 `volumes` 不覆盖旧批次、不清空目标、不自动回切、不切换外部流量。已接入的本地业务入口切换使用 `takeover`；经 HAProxy 复制和回切使用单独审批的 `cycle`。
