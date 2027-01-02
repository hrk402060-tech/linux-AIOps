# 隔离恢复后的自动接管

`takeover` 在[整集群恢复](continuity-run.md)成功后运行。获批窗口内连续发现主站故障，自动核对备站并切换业务入口。仅支持已接入统一写入栅栏、具有独立数据检查点的业务；不改变 DNS、生产路由器或 Kubernetes 网络，不将同身份副本并回生产网。

## 一次性接入

1. 在恢复运维机准备独立于原集群的入口。使用单台 Linux、Python 3.12、后端依赖及已有的 libvirt 控制权限。网关由专用受信账号独占，持久本地文件系统须支持 `flock`、目录同步和原子重命名。网关路径长度小于 65 字节。父目录不可由组或其他用户写入。禁止复制、重置或回滚运行中的网关目录。
2. 同一账号运行两个受信业务适配器，各自在网关目录监听 `<站点 UUID>.sock`。用受控通道访问各自站点，在恢复网络仅暴露指定业务。前置代理对每个新请求连接 `<网关目录>/active.sock`，禁用上游连接复用。不得有绕过适配器的业务入口、定时写者、队列或外部写入。备站待命期间只读。
3. 先创建全新网关，首次授权原站，写入代次为 1、检查点为 0；当前目录为源码根目录，设置 `PYTHONPATH=scripts`，并将示例 UUID、目录改为现场批准值。

```python
from pathlib import Path
from continuity_gate import initialize

initialize(Path("/srv/ingress/store"), "00000000-0000-0000-0000-000000000041")
```

4. 所有业务修改必须通过适配器，**独占锁保持到事务持久提交或确认撤销**。适配器按本端固定站点 ID 和获批代次调用下例，拒绝无授权写入，包括旧连接上的写入。`commit_business_transaction` 为业务方实现的同步事务，检查点随业务数据一起提交。不能保证进程退出后不再有悬挂写入、不能确认写入结果或依赖异步外部写入的业务，不得启用。

```python
from continuity_gate import writer

with writer(gateway_path, local_site_uuid, authorized_generation) as checkpoint:
    commit_business_transaction(request, checkpoint=checkpoint)
```

5. 每次准入前栅栏先持久增加检查点。即使事务没有提交，旧接管计划也作废，须独立对账。使用 `continuity_gate.owner(gateway_path)` 查询当前 `site`、`generation`、`checkpoint`、`active`。**只有冻结审批所用的检查点后没有新写入，旧备份才允许接管**。有持续写入的业务需要独立复制并重新签收匹配的检查点；本工具不复制增量日志。
6. 适配器须提供只读 `GET /continuity/v1/ready`，不申请写锁。探测实际业务并读取已提交的检查点与已知业务标记，按下例返回 JSON，带 `Content-Length`、最多 4096 字节，无重定向。正常 200，服务不可用 503。主站返回自身 `site`，`recovery_batch` 可为 `null`；备站返回恢复清册的 `batch_id`、实际 `kube-system` UID 和原始标记内容的 SHA-256。不要硬编码健康成功或回显清册。

```json
{
  "site":"00000000-0000-0000-0000-000000000042",
  "cluster_uid":"00000000-0000-0000-0000-000000000009",
  "recovery_batch":"00000000-0000-0000-0000-000000000001",
  "checkpoint":28,
  "marker_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
}
```

## 审批和运行

从已签收的 `cluster` 清册复制 `cluster_id`、`cluster_revision`。按下例单独申请接管。`recovery` 指上次恢复清册的绝对路径；`receipt_sha256` 为该清册 `output/result.json` 的独立摘要。保留原归档、恢复清册、批次目录及每台虚机 XML。主备双方的站点标识必须不同。`generation`、`checkpoint` 依次为原站当前写入代次和已对账的写入检查点，备站代次为原代次加 1。时间、批次号、摘要、路径均为示例。

```json
{
  "mode":"takeover",
  "cluster_id":"00000000-0000-0000-0000-000000000002","cluster_revision":3,
  "batch_id":"00000000-0000-0000-0000-000000000005",
  "output":"/srv/recovery/00000000-0000-0000-0000-000000000005",
  "approved_at":"2027-01-02T08:00:00Z","expires_at":"2027-01-02T09:00:00Z","timeout_seconds":600,
  "recovery":"/srv/approved/restore.json",
  "recovery_sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "receipt_sha256":"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
  "marker_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "gateway":"/srv/ingress/store",
  "source_id":"00000000-0000-0000-0000-000000000041","target_id":"00000000-0000-0000-0000-000000000042",
  "generation":1,"checkpoint":28,"failures":3,"interval_seconds":5
}
```

```bash
python3 -B scripts/continuity_run.py check --manifest "$PLAN" --manifest-sha256 "$PLAN_SHA"
python3 -B scripts/continuity_run.py run --manifest "$PLAN" --manifest-sha256 "$PLAN_SHA" --confirm "$BATCH_ID"
```

`check` 只读。`run` 监视至超时或切换；`failures` 为 2–30，`interval_seconds` 为 1–60。主站 503、套接字消失、拒绝连接或超时计为故障；响应格式或身份异常拒绝切换。健康响应重置连续次数。达到阈值后复查隔离网络、虚机 UUID、启动 ID、etcd、API、节点、卷和工作负载，再独占写入栅栏，重新探测备站与主站。持锁冲突、主站恢复、审批过期或检查点变化均阻断。

## 中断处理

- `fencing_source` 之前：查看主备实际状态及 `owner.json`，不重用已执行批次。
- `source_fenced`：原授权已撤，备站尚未开放写入。`entry_switched` 表示 `active.sock` 已原子替换，仍须确认实际入口探测。任何一步故障都可能保持两端禁写；禁止手动重置检查点或直接启动旧写者。
- `target_writer_enabled`：新站已获授权，原站不得回写。仅有 `result.json` 且状态 `takeover_ready` 才可标记成功。证据不完整时，独立核对 `owner.json`、实际路由、两端数据、业务审计和当前进程状态。完成对账及重新审批前不回切。

验证：Linux 断网测试在两个本地 Unix 套接字上实际请求、切换入口和检查写入栅栏。虚机与集群 API 使用受控替身；不代表实际客户集群完成灾备演练。
