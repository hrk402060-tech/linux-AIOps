# 管理站 PostgreSQL 16 备份与恢复校验

适用于按本次安装流程建立的独立管理站，数据库迁移版本 `20261231_61`、`public` 下 84 张表（含 `alembic_version`）。仅处理数据库。应用停写、外部配置保管、服务切换和切回由安装维护流程负责。不要给现有正式站补标签以调用此工具。

## 执行前

1. 使用 Linux、Python 3.11+ 和本机 Docker CLI，运行 `scripts/management_backup.py`。无需宿主机安装 PostgreSQL 客户端。Docker 使用本机套接字；数据目录所在文件系统需支持 `renameat2(RENAME_NOREPLACE)` 和目录同步。
2. 维护流程提供同一安装的 `INSTALL_ID`（32 位小写十六进制）、源数据库容器名 `SOURCE_DB` 和全新候选数据库容器名 `CANDIDATE_DB`。两个容器具有 `io.workposition.install=$INSTALL_ID`、`io.workposition.role=database` 标签。各自使用独立命名卷挂载到 `/var/lib/postgresql/data`，无端口发布，仅连接一个内部 Docker 网络或完全断网。
3. 容器内 PostgreSQL 16 通过 `/var/run/postgresql`、5432 端口接受本地 `postgres` 系统用户的 `postgres` 数据库身份，无需交互密码。普通登录角色 `manager` 拥有 `management` 库及业务对象。候选使用**全新初始化**的实例，仅预建角色和空库，不运行应用或迁移，不复制原数据卷。
4. 先暂停所有写入方，包括定时任务、后台进程、人工操作和自动重连，等待数据库连接退出。保持源 PostgreSQL 运行。预检会拒绝其他客户端连接和未决预备事务，但不能代替维护窗口。尤其是序列不受事务快照隔离。

## 备份

将 `BACKUP_DIR` 设为受限目录下的**未存在**路径；上级目录须已存在、由操作人控制且有足够空间。归档包含敏感业务数据，使用受控加密存储。

```bash
python3 scripts/management_backup.py backup \
  --container "$SOURCE_DB" --install-id "$INSTALL_ID" \
  --directory "$BACKUP_DIR"
```

只有退出码 0 且输出 JSON 的 `status` 为 `backed_up` 才算备份完成。将 `manifest_sha256` 连同安装标识、时间、版本和维护记录存入**独立可信位置**。不能在恢复时对收到的清单自行计算摘要来代替该记录。摘要只做完整性校验，不是数字签名。

目录可整体改名或移至其他受信 Linux 主机。保留以下两个普通文件的名称和字节内容，不用符号链接；目录权限设为 `0700`，文件为 `0600`。归档、清单本身均未加密。

- `management.dump`：容器内 `pg_dump -Fc` 生成的单库逻辑归档。
- `manifest.json`：安装和源实例标识、UTC 时间、归档 SHA-256、版本、逐表行数、序列和索引摘要。统计和导出共享同一只读事务快照；完成前再检查序列和最新统计。

另行通过受控渠道保管安装标识、应用版本与镜像、运行配置、数据库角色配置、加密和签名密钥、证书、上传文件及其他持久化目录。不要把这些内容写入归档清单、命令行或日志。异机重建时须恢复同一安装的配置与密钥，并使用匹配版本的程序、PG16 和兼容的字符集及排序规则。归档不包含其他数据库、全局角色和授权，也不包含外部设备或 Kubernetes 业务数据。

## 恢复和验收

从独立记录取得 `MANIFEST_SHA256`。恢复时会把输入归档复制到私有临时文件进行校验，确保临时盘至少有一份归档的可用空间，候选卷还须容纳解压后的数据库、索引和事务日志。只使用来自可信管理站的备份。

```bash
python3 scripts/management_backup.py restore \
  --container "$CANDIDATE_DB" --install-id "$INSTALL_ID" \
  --directory "$BACKUP_DIR" --manifest-sha256 "$MANIFEST_SHA256"
```

工具核对清单和归档摘要，拒绝源实例、非空库或其他安装的数据库。使用 `pg_restore --single-transaction --exit-on-error --no-owner --no-acl --role=manager` 恢复，业务对象由 `manager` 持有。不会清表、删库或切换应用。

只有退出码 0、`status=verified` 且输出对应原清单时，候选才可进入应用验收。校验覆盖迁移版本、84 张表的名称和各自行数、序列定义及 `last_value`/`is_called`、索引定义、有效性、已验证约束和对象归属，不逐字段比对业务内容。继续由维护流程检查应用登录、权限、关键记录读取与必要的写入，再决定是否切换。

失败时保持候选与业务隔离，保留原库和原归档。导入失败会回滚该次数据库事务；导入成功后若统计不符，候选可能已有数据，**不得接入、清空或原地重试**。查明原因后新建独立空卷及候选实例再恢复。需要切回时先阻止新写入，确认候选是否已有需保留的新数据，再由维护流程重新指向原库；工具不会合并两边变更。
