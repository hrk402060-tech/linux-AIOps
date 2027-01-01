# 独立管理站异机迁移

适用于 `e31ba13` 及本版单机 Docker 独立管理站（单或双 API、PostgreSQL 16、迁移 61、84 表）。只迁移当前活动库和该库有完成记录的加密备份。原站旧卷、待切换库、网络配置、密码文件和密钥不随迁移包分发。多节点部署、原在线综合站及 Kubernetes 业务使用各自的恢复流程。

两端需先校验并解压本版离线包；即使源站是旧版，也使用本版包的工具。运行条件见 [安装手册](management-install.md)。以下命令由两端 Linux 管理员在各自解包目录执行。全程使用受控加密存储，迁移目录含未加密的数据库归档。预留至少一份额外归档、数据库恢复空间和备份卷空间。

## 1. 源站停写并导出

确认数据任务已完结，保留一个可用管理员。提前核对密钥保管方有来源站的 `master`，由独立受信流程在目标机提供其单行标准 Base64 文本文件，所有者 root、权限 `0600`，文件放在迁移目录和安装包之外。不要把整个 `private.json`、旧数据库密码或登录凭据放进迁移包。密钥不可用时，先不要停写。

```bash
tool=scripts/management_transfer.py
source_home=/opt/management-local
python3 -B "$tool" status --home "$source_home"
```

从输出核对 `phase=ready` 及来源 `id`，将该 32 位编号赋给 `source_id`。`payload` 指向管理员控制下尚不存在的目录，上级目录应已存在。执行 `export` 会停止源站入口和全部 API。任何一步失败先看状态，不要跳过。

```bash
payload=/var/backups/management-transfer-01
python3 -B "$tool" export --home "$source_home" --directory "$payload" --source-id "$source_id"
```

成功时 `phase=parked`，源站保持停写。将 `id`、`transfer_sha256` 独立登记并交给复核人。把整个目录通过受信渠道送至目标机，目录为 `0700`、文件为 `0600`，保持文件名和内容不变。`database/` 是原生归档与清单，`media/` 最多 2,048 件、每件最多 32 MiB、总计最多 8 GiB，`transfer.json` 绑定来源及文件清单。不要在目标机重新计算摘要来替代原始批准值。导出失败会尝试恢复源站；若进程被中断且阶段为 `backing_up`，先核实目标站未启用，再按安装手册恢复原站。

## 2. 新机校验与预备

在目标机将 `source_id`、`pin` 分别赋为独立登记的来源编号、`transfer_sha256`。`payload` 指向送达目录，目标安装路径必须从未使用过。`keyfile` 仅存放在本机受控目录，参数只写路径。

```bash
tool=scripts/management_transfer.py
payload=/var/backups/management-transfer-01
target_home=/opt/management-recovered
keyfile=/run/management-restore/master
python3 -B "$tool" verify --directory "$payload" --source-id "$source_id" --transfer-sha256 "$pin" --key-file "$keyfile"
python3 -B "$tool" receive --home "$target_home" --directory "$payload" --source-id "$source_id" --transfer-sha256 "$pin" --key-file "$keyfile" --api-replicas 2 --bind 127.0.0.1 --port 18088
```

`verify` 只核对包、摘要和密钥。`receive` 创建全新安装编号、数据库身份和存储卷，恢复后核对表、行数、序列、索引、备份归属和文件摘要；撤销迁入会话并检查 API。`phase=staged` 表示预备完成，尚未发布入口。目标沿用原应用账号和主密钥，不生成临时管理员。迁入记录中的行数是源快照时的数量，不包括迁入审计等后续新增记录。

## 3. 单站启用与回退

独立确认原站为 `parked`，旧入口已撤下且无其他写入端。工具不跨主机执行隔离，`--source-offline` 是管理员对该前提的确认。

```bash
python3 -B "$tool" activate --home "$target_home" --source-offline "$source_id"
python3 -B "$target_home/scripts/management_install.py" status --home "$target_home"
```

重新登录目标站，核对平台状态里的迁入记录、业务目录、权限、审计，复验一份迁入的加密备份，再做一笔经批准的写入和读取。按现场制度撤下临时密钥文件并保留离线密钥托管。旧站保持停写。验收失败时先下线并隔离目标，核对目标端的新增写入，已写入的数据不会自动合并。确认放弃目标且只有旧站可写后，在**来源机**执行：

```bash
python3 -B "$tool" resume --home "$source_home" --destination-offline "$pin"
```

复查原站登录、业务记录和备份。此流程是有停写窗口的计划迁移，不能替代跨主机故障仲裁。
