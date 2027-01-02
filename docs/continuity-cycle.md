# HAProxy 接管、增量复制和回切

入口：Kubernetes 管理 → 变更预检 → 备份或恢复预检 → 整集群冷备 → 整集群一键恢复与在线多卷迁移 → 增量复制与回切。`cycle` 在批准窗口内值守一次。主站持续故障后切备，备站新增数据反向复制，主站连续健康后回切。先按[整集群恢复](continuity-run.md)获得 `isolated_ready` 回执。这里切换的是受控 HTTP 业务入口，不变更集群网络。

## 业务前提

本驱动适用于两个业务适配器通过同一台独立 Linux 入口机读写的有界键值数据。主站、备站在入口机各有一份 SQLite 业务数据文件，另有独立增量日志。入口机及其存储须在原业务集群故障时保持在线。仅支持下述协作接口，不能复制任意外部数据库、集群卷或入口机本身。需要迁移运行中的虚机磁盘时使用[在线磁盘迁移](continuity-mirror.md)。

沿用[写入栅栏](continuity-takeover.md)的权限、持久目录、业务一致性及单入口条件。用同一个专用账号运行网关、HAProxy、适配器与切换作业。网关路径限英文、数字、`_`、`.`、`-` 和 `/`，小于 65 字节。存储须支持可靠的本地事务、目录锁和持久同步；禁止网关目录被直接改动、还原或复制启动。业务适配器须独立探测各自真实后端的健康状态。**所有业务写入**都通过下方接口，无旁路任务。

在仓库根目录设置 `PYTHONPATH=scripts`。以下 ID、路径和时间仅为示例。先为新业务创建全新的网关，勿在已有 `takeover` 目录上重复初始化。

```python
from pathlib import Path
import continuity_replica as data

hub = Path("/srv/ingress/orders")
stream = "00000000-0000-0000-0000-000000000081"
primary = "00000000-0000-0000-0000-000000000041"
standby = "00000000-0000-0000-0000-000000000042"
data.initialize(hub, stream, primary, standby)
initial = data.read(hub, stream, primary)
```

1. 主备适配器分别绑定 `<网关>/<站点 UUID>.sock`。读取使用 `data.read(hub, stream, local_site)`，返回 `values`、`checkpoint`、`marker_sha256`。平台不接收这些业务值。`GET /continuity/v1/ready` 使用[接管手册](continuity-takeover.md)的 JSON 格式，检查点和摘要必须取自本端最新读取。主站 `recovery_batch` 为 `null`，备站填已核验的恢复批次 UUID。业务不可用返回 503，健康返回 200，健康查询不得申请写锁。
2. 每次新业务写入固定本端站点 ID 和本次授权代次，调用 `data.write(hub, stream, local_site, generation, {"order:8": "paid", "old": None})`。值为字符串，`None` 删除。键限英文字母、数字、`._:-`，长度 1–128。每批最多 64 项、序列化后 64 KiB；每站点最多 50,000 项、快照 16 MiB。单轮最多追平 10,000 条日志。为日志和业务副本预留独立容量，未提供自动截断。初始代次为 1，切备为 2，回切为 3；旧请求不可重取新代次自动重放。调用成功才应答确认。跨进程调用无法确认时先对账。
3. 业务变更先推进写入栅栏，再持久化日志和本端值。镜像按序读取增量，核对上一摘要、序号、增量校验和、完整快照与授权进度。写者和切换过程共用目录锁。日志失联、更新结果不确定或站点摘要不匹配均会阻断切换；无法保证故障时一直可写。

## HAProxy

专用 HAProxy 3.0 单进程配置示例。业务域名的 HTTPS 前端接到同一个 `business` 前端或其 `public.sock`；上游不得绕过映射。`public.sock` 是入口复核地址，管理套接字仅限本机。`routes.map` 由初始化创建，首次内容为 `app primary`。HAProxy 配置中的目录与站点名必须跟批准清册一致。启动前在专用环境用 `haproxy -c -f "$CONFIG"` 检查配置，运行期间不得有其他控制器写该映射或重载服务。

```text
global
  stats socket /srv/ingress/orders/admin.sock level admin mode 600
defaults
  mode http
  timeout client 5s
  timeout connect 3s
  timeout server 5s
  option http-server-close
frontend business
  bind /srv/ingress/orders/public.sock mode 600
  use_backend %[str(app),map(/srv/ingress/orders/routes.map)]
backend primary
  server a /srv/ingress/orders/00000000-0000-0000-0000-000000000041.sock
backend standby
  server b /srv/ingress/orders/00000000-0000-0000-0000-000000000042.sock
```

## 审批、执行及核对

复制[接管清册示例](continuity-takeover.md)并独立批准新批次。`mode` 改为 `cycle`，增加 `stream`（初始化时的 UUID 字符串）、`returns`（连续健康次数，2–30）。`generation` 为原站当前授权代次；`checkpoint` 和 `marker_sha256` 为已核准的历史起点，例如初始化后 `initial` 的两个字段，后续允许新增写入。`timeout_seconds` 覆盖整个值守和回切过程。原站及备站适配器、恢复清册、回执和虚机仍须可核验。

```bash
python3 -B scripts/continuity_run.py check --manifest "$PLAN" --manifest-sha256 "$PLAN_SHA" --expect-mode cycle
python3 -B scripts/continuity_run.py run --manifest "$PLAN" --manifest-sha256 "$PLAN_SHA" --expect-mode cycle --confirm "$BATCH_ID"
```

`check` 核对回执、隔离集群、业务检查点、写入代次、HAProxy 文件和运行时映射。`run` 持续复制并观察故障。达到 `failures` 阈值后重新检查隔离集群并再次追平。撤销旧写权限后，原子更新磁盘 map，通过 HAProxy 管理套接字更新运行时映射，复查 `public.sock` 实际站点、摘要和代次，最后才开放备站写入。反向复制并通过 `returns` 次连续主站健康验证后，以相同步骤回切。成功回执 `returned` 的 `forward_records` 和 `return_records` 记录两个方向实际增量数。

超时不会强行回切。若最后记录是 `standby_verified` 或 `replicating_to_primary`，备站可能已接收业务，须核对 `owner.json`、两侧 `data.read`、日志与实际入口后另行制定回切计划。若处于 `fencing_*`、`switching_to_*` 且 `active=false`，两端都不得写入。核实所有数据和控制状态前禁止改写映射、手动改代次或直接启动旧业务。未完成的作业不得冒充回切成功。

验证：断网 Linux 中 HAProxy 3.0.11 的真实 HTTP 前端、管理套接字和两个合成适配器，完成主站提交、503 切备、备站提交、反向追平和回切后第三次提交；正反各复制 1 条。缺失应答、旧写者拒绝、删除和日志损坏另验。集群探测使用隔离替身。复现入口：`backend/tests/test_continuity_cycle.py`，须提供 `haproxy` 可执行文件。
