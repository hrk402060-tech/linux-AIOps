# 独立管理站 PostgreSQL 16 同步切换演练

用途是验证同一台 Linux Docker 主机上，主库进程突然退出后，已经同步确认的合成事务能否在备库提升后读回，新连接能否继续写入。演练只有一个临时主库和一个临时备库，不接受业务数据库、现有容器、挂载、网络、地址或登录参数。不能用于生产选主，也不验证跨物理机故障、应用连接池切换或生产恢复时限。

## 执行

需要 Python 3.11 或以上版本、本机 Docker 引擎以及已加载的独立版 Linux `postgres:16-alpine` 镜像。使用经过核验的本机镜像 ID，格式为 `sha256:` 加 64 个小写十六进制字符。脚本不会拉取镜像、发布主机端口或挂载主机目录。两个脚本 `management_pg_drill.py` 和 `management_pg_lab.py` 须在同一目录。

在已核验的独立版离线包根目录运行：

```bash
image_id=$(python3 -c 'import json; print(json.load(open("images.json", encoding="utf-8"))["db"])')
python3 scripts/management_pg_drill.py --image "$image_id" --schema "$PWD/empty.dump"
```

`--schema` 只接受独立版安装包的可信常规文件 `empty.dump`，须为绝对路径、无链接且不超过 8 MiB。用标准输入传给临时主库，分开还原表结构和 `public.alembic_version` 版本记录，校验 84 张业务表、版本 `20261231_61` 与空用户表。省略此参数时只验证合成事务，`management_tables` 为 0。禁止传入现场数据库备份。

## 通过条件

1. 每次运行生成随机编号及临时凭据，创建带 `io.workposition.pg-drill` 和角色标签的内部网络、两个无外部挂载的本地数据卷。主库创建演练库和独立 `rehearsal` schema。候选库用 `pg_basebackup -R -X stream` 从临时主库初始化。
2. 主库只允许一个预期的 `streaming`、`sync` 复制会话。三笔带本轮随机标记的事务分别以 `synchronous_commit=remote_apply` 提交；核对备库的集群标识、只读恢复状态、标记集合、接收及重放位置。
3. 发送 `KILL` 模拟主库突停。确认其已退出、退出码为 137、禁止自动重启，再移除旧主容器。复查旧卷没有挂载、网络只剩候选、候选已重放到确认位置且没有积压。再次核验隔离后才执行 `pg_promote`。连接失败本身不能触发提升。
4. 通过新建的数据库连接验证三笔标记，并用 `manager` 角色写入第四笔，再从另一条连接复读全部四笔。复查单一运行节点及旧卷隔离。最终按本次标签回收容器、卷和内部网络，并核对无残留。

## 读报告

退出码为 0、JSON 的 `status` 为 `passed` 且 `cleanup_verified=true` 才算通过。`acknowledged` 与 `recovered` 必须均为 3，`old_primary_fenced`、`replay_verified`、`single_writer` 和 `reconnect_write_verified` 均须为真。报告不含主机、容器编号、密码、库内内容或随机标记。

`promotion_ms` 从开始故障操作计到提升完成，包含隔离和核对时间；`failover_ms` 从相同起点计到新连接写入、复读和单写复查全部完成；`elapsed_ms` 包括初始化与回收。结果受本地 Docker 调用、磁盘及主机负载影响。

运行失败时看 `stage`：`preflight` 检查本机引擎、镜像 ID 和可信空库文件；`initialize` 检查临时资源和空库版本；`replicate` 检查同步及标记；`fence` 或 `promote` 代表隔离、追平或提升未通过；`reconnect` 表示新主复验失败。脚本在退出时尝试回收。`cleanup` 失败或外部强制中断时，由本机管理员按本次演练编号和角色核对残留，只处理确认属于该次演练的资源。不对现有站点执行重启、提升或切流。
