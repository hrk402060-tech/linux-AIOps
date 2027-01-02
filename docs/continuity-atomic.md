# 协作式对象卷不停机迁移

模式 `atomic` 适用于单台 Linux 写入网关上的 2–16 个独立可写文件卷，应用以统一事务目录读写对象。复制期间应用保持运行，源卷不缩容，所有卷在一次目录事务中切换。新写入会增加读写成本，切换存在正常的目录锁竞争；不提供零延迟保证。

直接写入的 POSIX 目录、数据库文件、块设备、任意未改造的 Kubernetes 应用不适用。普通文件卷仍使用[带停写窗口的 `volumes` 模式](continuity-run.md)。本功能只切换对象存储，不切换集群网络或运行中的计算节点。

## 接入业务

1. 应用及迁移进程使用同一专用账号、同一挂载命名空间、Python 3.12 和脚本目录。为每个逻辑卷准备独立空挂载点，必须整体读写挂载、无嵌套或别名。挂载点由专用账号所有，不可由组和其他用户写入，支持目录锁、`fsync`、`renameat2` 及写后可见。独立核对实际存储后端，同一物理卷不可重复使用。迁移期间禁止卸载、重新挂载、替换或直接修改卷内内容。
2. 在独立持久本地磁盘准备目录，如 `/srv/control`，由专用账号独占，权限 `0700`。SQLite 目录数据库、临时日志、审批与输出批次都须位于移动卷之外。不可在不同主机各运行一份目录副本。每次读写都调用 `Group`，不得缓存实际存储路径。仅新建业务时初始登记一次；已有目录用 `Group(path, group_id)` 打开。
3. 以源码根目录为当前目录，设置 `PYTHONPATH=scripts`。以下示例在全新、已获批准的卷上执行，会写入实际对象。上线前须独立校验组 UUID、路径及 `mount_identity` 摘要。目录、对象和备份均按业务数据保护。

```python
from pathlib import Path
from continuity_live import mount_identity
from continuity_objects import Group

def mounts(prefix):
    result = {}
    for key in ("orders", "files"):
        path = Path(prefix) / key
        result[key] = {"mount": str(path), "mount_sha256": mount_identity(path, False)}
    return result

group_id = "00000000-0000-0000-0000-000000000071"
catalog = Path("/srv/control/objects.db")
group = Group.create(catalog, group_id, mounts("/srv/source"))
group.put({("orders", "v1"): b"order-8", ("files", "v1"): b"receipt-8"})
same_snapshot = group.read([("orders", "v1"), ("files", "v1")])
```

每次 `put` 或 `read` 最多 64 条，单对象最多 8 MiB。`put` 的键是 `(逻辑卷名, 对象名)`，值为 `bytes` 或表示删除的 `None`。同一个 `put` 中的所有新增、覆盖和删除同时提交；同一次 `read` 从同一快照读取，缺失为 `None`。单独两次读取可能跨版本。只移动当前目录引用的对象，预检上限为 100,000 个不同卷内对象、64 GiB，另须为并发写入和元数据预留可用空间。不可变对象不会自动清理。

## 执行

按[批准清册](continuity-run.md)准备公共字段。`cluster_id` 和 `cluster_revision` 对应现场审批的业务来源登记，`group_id` 和 `generation` 用于运行时核验存储组。`group.describe()` 返回当前 `generation`、`roots` 和 `pending`，已有镜像时不能启动另一迁移。`source` 须与 `roots` 一致，`target` 必须具有完全相同的逻辑卷名，路径和卷身份全部独立。管理员按实际挂载及外部批准清单核对，以下值仅示意。

```json
{
  "mode":"atomic",
  "cluster_id":"00000000-0000-0000-0000-000000000002","cluster_revision":3,
  "batch_id":"00000000-0000-0000-0000-000000000006",
  "output":"/srv/recovery/00000000-0000-0000-0000-000000000006",
  "approved_at":"2027-01-02T08:00:00Z","expires_at":"2027-01-02T09:00:00Z","timeout_seconds":900,
  "catalog":"/srv/control/objects.db","group_id":"00000000-0000-0000-0000-000000000071","generation":1,
  "source":{
    "orders":{"mount":"/srv/source/orders","mount_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
    "files":{"mount":"/srv/source/files","mount_sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
  },
  "target":{
    "orders":{"mount":"/srv/target/orders","mount_sha256":"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"},
    "files":{"mount":"/srv/target/files","mount_sha256":"dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd"}
  }
}
```

```bash
python3 -B scripts/continuity_run.py check --manifest "$PLAN" --manifest-sha256 "$PLAN_SHA"
python3 -B scripts/continuity_run.py run --manifest "$PLAN" --manifest-sha256 "$PLAN_SHA" --confirm "$BATCH_ID"
```

预检复读所有当前对象。正式执行独占各卷迁移锁，在目录登记候选镜像，此后每次新写入提交前均写入并复读两端。后台按不可变快照复制已有对象。目标出错时撤销候选，源端继续提交。切换前重查两侧挂载、审批时间、镜像批次和目录版本，单事务更新全部卷映射并增加代次。迟到写入若发现代次变化，先改写新目标再提交。成功回执为 `atomic_ready`，其中 `copied_objects` 和 `copied_bytes` 仅指镜像启用后取得的快照，不含随后新增写入。

## 中断处置

- 未确认时，核对 `events.jsonl`、`group.describe()` 和业务记录。已切换至新代次时，以新目录为准，不直接回指旧卷。旧卷保留给尚未结束的快照读取者，不自动删除；需要回迁时将当前活动组迁入另一组空卷。
- 若原进程已退出、`pending` 仍指向旧批次、源代次未变，在完成独立核对和批准后执行 `from continuity_atomic import abandon`，然后 `abandon(group, original_batch_id, original_generation)`。两参数为原批次 UUID 字符串和原代次整数。该操作会重新检查迁移锁及目录，拒绝正在运行、错误批次或已切换的目录。仅取消候选，不删除文件。重新迁移应使用新批次和空目标。
- 网关目录本身不可用、源卷故障或不能安全持久提交时，应用依然可能失败；按业务恢复流程处理，不能以复制缓存替代目录。Linux 测试使用四个独立 tmpfs 挂载和并发应用客户端覆盖跨卷更新、删除及切换，未对客户服务做数据迁移。
