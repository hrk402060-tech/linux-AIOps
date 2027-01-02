# 运行中虚拟磁盘迁移

入口：Kubernetes 管理 → 变更预检 → 备份或恢复预检 → 整集群冷备 → 整集群一键恢复与在线多卷迁移 → 在线磁盘迁移。`mirror` 在独立 QEMU 宿主机上调用本机私有 QMP 接口，迁移同一运行中虚机的整组磁盘。来宾继续使用原来的设备，文件系统、数据库和裸块设备无需修改应用代码。镜像和切换增加 I/O 开销，不保证零延迟。

## 使用条件

- Linux、Python 3.12，验证版本为 QEMU 10.0.13。支持直接管理的 QEMU、明确虚机 UUID、专用账号、私有 Unix QMP、可读取对应进程的 `/proc/<pid>/fd`。QEMU、操作脚本和磁盘文件使用相同专用账号。控制接口不能暴露到网络。不要直接操作由 libvirt、云厂商或其他编排系统管理的监控接口。
- 单机 1–16 块独占、可写、无后端链的 raw 普通镜像文件，每盘最大 16 TiB，大小是 512 字节的整数倍。必须列出所有已插入镜像的设备，使用显式 `-drive id=...`，不支持光驱等混合配置。来宾可以在磁盘上建立文件系统、运行数据库或直接写块。该驱动不对物理磁盘、裸机进程、独立外部数据库或任意 CSI 卷在线搬迁。
- 原盘和目标路径在同一宿主机可见，可来自不同存储设备。目标目录必须支持 `posix_fallocate` 并有整盘可用空间。所有路径为普通绝对路径，不含空格、链接或组及其他用户可写的受控目录。新目标不得存在，原盘始终保留。切换后旧盘不再更新。
- 使用唯一启动清单，所有启动、切换和维护程序都必须尊重其父目录的独占 `flock`。禁止并发快照、备份、热插拔或变更磁盘。关闭任何绕过清单的自动重启策略，准备已验证的独立业务备份。

## 启动清单与审批

虚机启动工具须在启动前检查清单 UUID 和 `state=ready`，完全按 `devices` 取文件，不得回退到静态旧路径。启动命令保持原总线、设备参数和顺序，`devices` 字典只提供按设备 ID 查找的路径。清单位于独立目录，例如 `/srv/control/boot.json`。

```json
{
  "vm_uid":"00000000-0000-0000-0000-000000000091",
  "generation":1,"state":"ready",
  "devices":{"data":"/srv/old/data.raw","logs":"/srv/old/logs.raw"}
}
```

QEMU 参数片段：`-uuid <虚机UUID> -qmp unix:/srv/control/vm.sock,server=on,wait=off -drive file=/srv/old/data.raw,format=raw,if=none,id=data -device virtio-blk-pci,drive=data,id=dev-data`。按现有配置为每盘提供参数。不要用此片段重启生产虚机。

`stat -c '%d %i %s' /srv/old/data.raw` 输出源文件的十进制 `dev`、`ino`、`bytes`。复核人独立检查正在运行的 QEMU PID、UUID、设备映射及启动清单原始字节 SHA-256。`cluster_id` 和 `cluster_revision` 对应审批登记。`speed_mib` 为每盘 1–4096 MiB/s，`timeout_seconds` 最多 3600 秒，按实际带宽和脏数据速率预留时间。下面为示例，不可直接用于现场。

```json
{
  "mode":"mirror","cluster_id":"00000000-0000-0000-0000-000000000002","cluster_revision":2,
  "batch_id":"00000000-0000-0000-0000-000000000006",
  "output":"/srv/recovery/00000000-0000-0000-0000-000000000006",
  "approved_at":"2027-01-02T08:00:00Z","expires_at":"2027-01-02T09:00:00Z","timeout_seconds":900,
  "qmp":"/srv/control/vm.sock","pid":2134,"speed_mib":64,
  "vm_uid":"00000000-0000-0000-0000-000000000091","mapping":"/srv/control/boot.json",
  "mapping_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "disks":[
    {"device":"data","source":"/srv/old/data.raw","target":"/srv/new/data.raw","dev":21,"ino":123,"bytes":33554432},
    {"device":"logs","source":"/srv/old/logs.raw","target":"/srv/new/logs.raw","dev":21,"ino":124,"bytes":33554432}
  ]
}
```

```bash
python3 -B scripts/continuity_run.py check --manifest "$PLAN" --manifest-sha256 "$PLAN_SHA" --expect-mode mirror
python3 -B scripts/continuity_run.py run --manifest "$PLAN" --manifest-sha256 "$PLAN_SHA" --expect-mode mirror --confirm "$BATCH_ID"
```

## 执行与异常

1. 预检核对 PID、UUID、虚机运行状态、设备集、读写属性、镜像身份和无其他块作业。执行时独占清单目录，新建并预分配目标，原子写入 `state=blocked`，从这一步起禁止重启。
2. `drive-mirror` 使用 `sync=full`，QEMU 负责同步来宾的持续写入。全部作业就绪且无错误后才开始切换。每次 `block-job-complete` 前核对剩余作业，完成后核对运行状态、全部设备及实际打开文件。此过程不暂停虚机，各盘依次切换，不是硬件多盘原子快照。
3. 所有新盘均已生效后整体更新启动清单，代次增加 1、状态恢复 `ready`。核对批次目录 `events.jsonl`、`result.json` 和 `mirror_ready`，再验业务及独立备份。不得用单盘镜像替代应用一致性备份。
4. 超时、控制连接中断或部分切换时，磁盘作业仍可能继续。保持虚机和两组磁盘原状，禁止重试、重启、删除或回写。按 `query-uuid`、`query-status`、`query-block`、`query-block-jobs`、实际文件身份和批次日志逐盘查明当前写者。已切换的盘不能直接切回旧文件；在授权窗口内对账并独立复核启动清单后，才能恢复启动。状态不明时维持阻断。

## 隔离验证

一次性 Debian 13 容器安装 `qemu-system-x86`、`qemu-utils`、`linux-image-amd64`、`busybox-static`、`cpio`、`sqlite3`、`e2fsprogs` 后断开网络，使用 `python3 -B backend/tests/continuity_qemu_lab.py`。实验用 TCG 合成 Linux 来宾，普通文件与 SQLite 分别位于独立 ext4 文件系统，第三盘直接写块。三盘合计 100,663,296 字节，切换前、期间、之后持续写入序号 2、8、9。正常关机后只用新盘启动，三者读回 9 且 SQLite 完整性检查通过。实测序号随主机性能变化。另测目标占用、错误 UUID、同步失败、模式错误及切换应答丢失。未操作客户虚机。
