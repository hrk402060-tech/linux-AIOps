# 单个 PVC 的离线文件迁移

两个独立集群间的 2–16 个 CSI 共享文件卷可使用[在线多卷迁移](continuity-run.md)，在线预复制后安排停写追平。本文仍为独立单卷离线流程。

适用范围：两个集群各自独立的普通 `Filesystem` PVC，源业务可停写，文件按字节迁移，目标能接受新文件属主和权限。每批只允许一个源卷和一个空目标卷，适合没有可移植原生快照的场地。该操作独立于 [Velero 七步验收](continuity.md)，不能填充原生快照计数或替代应用交接。数据库、多卷一致性、原始块设备和有持续写入的业务须使用其专用备份流程。

在专用 Linux 工作 Pod 内使用 Python 3.11+，将 `scripts/continuity_volume.py`、`scripts/continuity_volume_media.py`、`scripts/continuity_contract.py` 同目录只读投送。脚本不调用集群 API、外部程序或网络。停写、创建空卷、挂载、独立核验身份及运输介质均由受控现场流程执行。

## 准备

1. 停止业务写入并完成应用一致性检查，暂停自动拉起写进程。确认两个集群、命名空间、PVC、PV 的 UID 均独立，两个 PVC 为 `Bound`，PV 的 `claimRef` 分别指向对应 PVC 的名字、空间和 UID。另由存储方核对底层物理卷身份，禁止源卷别名、克隆回指同一存储或其他供写挂载。`ReadWriteOnce` 本身不能保证全程单写。
2. 工作 Pod 不挂服务账号令牌，不运行其他业务，按最小权限设置非 root UID。以 Downward API 把 `metadata.uid` 传入环境变量 `POD_UID`。源端全程只读挂载独立 PVC 根 `/volume`，不可用 `subPath` 或嵌套挂载。目标导入时整卷独占读写，空卷根目录必须可写且完全为空。目标复核另起只读 Pod。两端的工具、证据和临时介质路径须在 PVC 之外，父目录私有、无其他进程改动。
3. 源卷根下只能有一个普通目录 `data/`，至少含一个常规文件。允许多级目录、空目录、空文件、二进制和可打印 UTF-8 名称。拒绝硬链接、软链接、设备、管道、嵌套文件系统、特殊路径分量和反斜杠。禁止将机密、凭据或不在审批范围的数据混入此卷。最多 100,000 个条目、64 GiB 文件总量、32 层、路径 2,048 字节、单段 255 字节。
4. 从只读源挂载取得文件树摘要：

```bash
python3 -B /tool/continuity_volume.py inspect --root /volume
```

`inventory` 是目录和文件的确定性 SHA-256 及统计，目录名排序后深度优先遍历；每项的类型、UTF-8 路径长度、文件长度、相对路径和原始文件字节都计入摘要。空目录参与。不会还原原有属主、ACL、扩展属性、时间戳、稀疏布局或可执行位；目标目录权限 `0700`，文件 `0600`，属主是导入工作用户。目标应用须可按此身份访问。

## 清册与独立观测

以下是格式示意，实际审批必须填入真实值。清册和观测均为不超过 256 KiB 的 UTF-8 JSON 普通文件，不允许额外字段和重复键。由审批人独立签收清册原始字节 SHA-256，核验人在每个操作前独立分发该次观测原始字节 SHA-256，不能从同一份未受信文件现场生成并声称完成验真。时间用 UTC `Z`。示例中的 `inventory` 用实际 `inspect` 的 `inventory` 整体替换。

```json
{
  "format":"offline-files-v1",
  "batch_id":"00000000-0000-0000-0000-000000000001",
  "approved_at":"2027-01-01T02:00:00Z",
  "expires_at":"2027-01-01T04:00:00Z",
  "source":{
    "cluster_uid":"00000000-0000-0000-0000-000000000002",
    "namespace":"orders","namespace_uid":"00000000-0000-0000-0000-000000000003",
    "pvc":"orders-files","pvc_uid":"00000000-0000-0000-0000-000000000004",
    "pv":"pv-source","pv_uid":"00000000-0000-0000-0000-000000000005",
    "volume_id_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  },
  "target":{
    "cluster_uid":"00000000-0000-0000-0000-000000000006",
    "namespace":"restore-orders","namespace_uid":"00000000-0000-0000-0000-000000000007",
    "pvc":"orders-files","pvc_uid":"00000000-0000-0000-0000-000000000008",
    "pv":"pv-target","pv_uid":"00000000-0000-0000-0000-000000000009",
    "volume_id_sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  },
  "inventory":{"files":3,"directories":2,"bytes":2097207,
    "content_sha256":"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"}
}
```

两端 `cluster_uid` 均使用各自 `kube-system` 命名空间 UID。`volume_id_sha256` 对同一稳定命名域内可唯一定位底层卷的规范标识按 UTF-8 无尾换行取 SHA-256，禁止用集群名、挂载点、PVC 名或任意随机数代替。若无法排除物理复用，停止操作。

每次 `export`、`import`、`verify` 的观测仅含以下字段。`identity` 由本次实际读取的集群、空间、卷身份填充，字段结构和对应的 `source` 或 `target` 完全相同，不可用清册预期值代替采集。工作 Pod 的 `claimName`、挂载路径与只读标志必须核对。工具把观测与清册、Pod UID、挂载点模式交叉检查；无法独立探测其他宿主上的写者。`observed_at` 须在审批后且距当前不超过 10 分钟，`writers` 为排除本工作 Pod 后实际活跃写者数，必须为整数零。

```json
{
  "batch_id":"00000000-0000-0000-0000-000000000001",
  "identity":{
    "cluster_uid":"00000000-0000-0000-0000-000000000006",
    "namespace":"restore-orders","namespace_uid":"00000000-0000-0000-0000-000000000007",
    "pvc":"orders-files","pvc_uid":"00000000-0000-0000-0000-000000000008",
    "pv":"pv-target","pv_uid":"00000000-0000-0000-0000-000000000009",
    "volume_id_sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  },
  "pod_uid":"00000000-0000-0000-0000-000000000010",
  "observed_at":"2027-01-01T02:12:00Z",
  "mount":"/volume","writers":0,"read_only":false
}
```

## 迁移和交接

各次命令前核对本次有效的 `$PLAN_SHA`、`$OBSERVED_SHA`，每次换 Pod 或切换挂载方式都需重新观测。介质为未加密的定长头和文件字节流，仅在已批准的受保护存储和运输通道中流转。工作目录须支持目录 `fsync` 和 Linux `renameat2(RENAME_NOREPLACE)`。

1. **源端只读导出**。继续停写，确保 `/media` 在源卷外且有足够空间。工具遍历源目录两遍，核对审批摘要，以不覆盖已有文件的方式发布介质。将成功返回的 `media_sha256` 经独立通道交给目标核验人。

```bash
python3 -B /tool/continuity_volume.py export --root /volume \
  --manifest /audit/plan.json --manifest-sha256 "$PLAN_SHA" \
  --observation /audit/source.json --observation-sha256 "$OBSERVED_SHA" \
  --media /media/transfer.bin
```

2. **导入已核准空卷**。确认独立目标卷没有任何对象，包括隐藏文件和 `lost+found`。接收方核对外部 `$MEDIA_SHA`，挂载读写模式。工具校验完整介质和批次，先在目标私有暂存目录内重建，重新读取所有文件并比对摘要，再一次性发布 `data/`。生产业务仍保持离线。

```bash
python3 -B /tool/continuity_volume.py import --root /volume \
  --manifest /audit/plan.json --manifest-sha256 "$PLAN_SHA" \
  --observation /audit/receive.json --observation-sha256 "$OBSERVED_SHA" \
  --media /media/transfer.bin --media-sha256 "$MEDIA_SHA"
```

3. **重建 Pod 后只读复验**。卸载并移除导入 Pod，新建只读 Pod，确认 PV、PVC、命名空间和集群身份都未变化。分别在目标和源端执行；源端将 `--side` 改成 `source`，使用对应的新观测。保留每次输出的清册、观测及介质摘要。

```bash
python3 -B /tool/continuity_volume.py verify --side target --root /volume \
  --manifest /audit/plan.json --manifest-sha256 "$PLAN_SHA" \
  --observation /audit/verify.json --observation-sha256 "$OBSERVED_SHA"
```

4. **受控业务核验**。确认源端停止写入且回退资源保留，才允许目标试写。用可删除测试值验证重建 Pod 后仍能读回，删除测试值，再次复验原数据。不允许同时把两端作为写主。目标尚无真实新增数据时可停目标写者、核对源摘要、验证源端接管，再反向演练。若已接收实际业务写入，先停写、对账、完成获批的增量回补，再决定是否切回。不得直接覆盖旧卷。

退出码 `0` 为当前操作成功；`1` 表示核验拒绝或 I/O 失败；`2` 为参数错误。若进程中断或文件系统报错，保留介质和源卷，隔离目标并核对实际状态。`data/` 已出现时不得重试覆盖，先只读复验。遗留 `.incoming-*`、身份漂移或批次过期时，停止操作，按审批流程另备空卷并重新核准身份。脚本不会清空卷、切换流量或自动签发交接回执。
