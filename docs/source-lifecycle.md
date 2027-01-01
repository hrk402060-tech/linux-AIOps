# 综合站源码维护：后端网络与旧站备份

统一脚本支持 `sh install.sh legacy-status --home /opt/linux-ops-platform` 只读检查。独立旧归档演练可用 `sh install.sh legacy-rehearse --help` 查看参数。

从完整、可信的源码目录运行 `sh install.sh`。实际维护需要 Linux amd64、root、本机默认 Docker 套接字、Compose v2 和 Python 3.11+。源码站的一般维护、升级和恢复参见[维护手册](platform-maintenance.md)。

## 源码单机站

首次安装时选择后端网络。默认 `isolated`，后端和 PostgreSQL 只连接内部网络。`egress` 将后端额外接入本项目的 `web` 网桥，允许按照宿主机路由和防火墙策略出站。两种模式都只发布前端端口。源码构建仍需要依赖来源。该参数仅用于源码单机站，外置数据库和离线包另按原入口安装。

```sh
SITE=/opt/ops-new
sh install.sh single --home "$SITE" --backend-network egress --check
sh install.sh single --home "$SITE" --backend-network egress
sh install.sh network --home "$SITE"
```

`network` 只读检查运行中的站点，核验服务、镜像、数据卷、Docker 网络归属、隔离属性、端口和后端 IPv4 默认路由，输出 `project`、`backend_network`、`database_internal` 和 `default_route`。它不访问外部网站。业务侧还须单独验证 DNS、目标端防火墙、证书和平台内对目标地址的授权。`egress` 本身不提供目标白名单。

旧源码站没有网络字段时按 `isolated` 校验。变更前确认维护窗口，暂停入口写入，等待作业结束并先处理网页待办。`PROJECT` 使用上条命令返回的完整项目名。以下两次切换按需要分别执行。

```sh
PROJECT='替换为 project'
sh install.sh set-network --home "$SITE" --confirm "$PROJECT" --target egress
sh install.sh network --home "$SITE"
```

```sh
sh install.sh set-network --home "$SITE" --confirm "$PROJECT" --target isolated
sh install.sh network --home "$SITE"
```

切换短暂停止前后端，保留 PostgreSQL、数据卷、应用镜像与上一版引用。后续升级和应用回退沿用当前网络策略。健康检查失败时尝试恢复旧配置；如果维护被中断且仍存在 `maintenance-pending.json`，确认原操作者已退出后用 `sh install.sh recover --home "$SITE" --confirm "$PROJECT"`，再检查 `network`。发现手工接网、数据库端口暴露或站点状态不匹配时会拒绝操作。

## 旧版挂载站

历史 `linux-vuln-sentinel` 站在主机上只读挂入 `backend/src`、`backend/migrations`、`frontend/dist`，使用 `sentinel` 角色和同名数据库。主机目录可能不是源码工作树；请从单独的新版源码目录运行下列工具。旧站只提供检查和原生备份，不执行接管、换卷、迁移、在线恢复或覆盖安装。

```sh
OLD=/opt/linux-ops-platform
sh install.sh legacy-status --home "$OLD"
```

只支持旧项目和显式指定 `--project linux-aiops-platform` 的改名项目；后者仍须保留历史 PostgreSQL 卷及其原属主。核验健康容器、绑定挂载、卷、网络、后端实际连接与本机 PostgreSQL 16 的数据库身份、迁移 `20261231_61` 及 84 张业务表。站点根目录、运行目录和首页须由 root 拥有且不可由组或其他人写入。其他布局由原运维流程处理。不会读取 `deploy/.env` 或打印数据库连接串。

`legacy-status` 返回成功只表示诊断已完成。先看 `phase` 和 `trusted`：

- `blocked`、`trusted: false`：`path_issues` 逐项列出站点相对路径和原因，`.` 表示根目录。没有确认编号，`operations` 为空，不能备份。基础路径不可信时只读目录项元数据，跳过站点应用、数据库及容器内命令，不将预期的数据库版本当作检查结果。对额外绑定挂载也会在执行容器内命令前核对权限。
- `verified`、`trusted: true`：站点身份及库检查均已通过。只有同时看到 `operations` 包含 `legacy-backup` 和完整的 `confirmation` 时，才可按下文执行备份。

原因 `non_root_owner` 表示属主不是 root，`group_writable`、`world_writable` 分别表示组或其他用户可写；`missing`、`unreadable`、`symlink`、`wrong_type` 分别表示缺失、无法读取元数据、符号链接、路径类型错误。多项可同时出现。例如根目录属主为 UID 1000 且模式为 `0777` 时，会同时显示前三个原因。先由现场运维从独立可信来源核对文件和部署历史。不要为了取得确认编号批量修改原站属主或权限。

顶层路径通过后，检查程序还会核对所有已挂载的运行目录及其内容。子项也必须由 root 持有、不可由组或其他用户写入，不接受符号链接和特殊文件。子项异常按挂载根目录汇总，不展示内部文件名。修正前不会进入应用容器核对数据库身份，也不会生成备份确认编号。

准备站外、root 独占、权限 `0700` 的归档父目录，`--output` 指向其中不存在的新目录。将 `CONFIRM` 替换为本次 `legacy-status` 的 `confirmation`。改名项目两条命令都须指定同一个 `--project`。

```sh
CONFIRM='替换为 confirmation'
POINT=/srv/private-archives/sentinel-point-001
sh install.sh legacy-backup --home "$OLD" --confirm "$CONFIRM" --output "$POINT"
```

备份在只读事务中导出快照，逐表计数和 `pg_dump -Fc` 共用该快照。完成后复查站点身份，原子发布 `management.dump`、`counts.txt`、`manifest.json`。请独立保管回执中的 `manifest_sha256`、`archive_sha256`、`counts_sha256`。恢复演练前核验三个文件摘要，在有足够空间和本地 `postgres:16-alpine` 镜像的隔离主机上执行：

```sh
EXPECTED='替换为独立保管的 archive_sha256'
python3 -B scripts/postgres_restore_drill.py --archive "$POINT/management.dump" \
  --counts "$POINT/counts.txt" --sha256 "$EXPECTED"
```

演练使用临时 PostgreSQL，验证迁移、表名与行数、无效索引和约束。归档不含应用配置、凭据主密钥与业务文件，三者须单独保护。旧站归档不能交给源码站 `restore`，也不能作为正在运行的旧库切换或覆盖依据。

## 旧归档导入源码站的离线演练

在独立 Linux 演练机上准备一套可信的源码单机安装，处于 `ready` 或保留卷卸载的 `detached` 状态，无未完成维护事务。预先保留对应的本地后端与 PostgreSQL 镜像。使用已在可信环境生成并保管的 `legacy-backup` 原始归档，所在目录权限 `0700`、文件 `0600`、属主 root，目录中仅保留上述三个文件。预留一份归档副本的临时磁盘空间及足够内存，临时数据库数据目录限 2 GiB，容器内存限 3 GiB。

```sh
LAB=/opt/ops-rehearsal
POINT=/srv/private-archives/sentinel-point-001
PIN='替换为归档时单独保管的 manifest_sha256'
python3 -I -B scripts/platform_legacy.py rehearse --home "$LAB" \
  --archive "$POINT" --manifest-sha256 "$PIN"
```

工具核对独立保管的清单摘要、归档和计数摘要，并对实际暂存副本再次验算。按演练站点已安装的后端镜像离线检查迁移头，使用该站点固定的 PG16 镜像在 `--network=none`、内存数据目录中创建空 `platform` 库和独立同名属主。单事务恢复后，按源码站规则验证库身份、迁移、管理员、数据任务状态、对象归属、索引、约束、表名和逐表计数；只在临时副本撤销旧会话。

成功回执包含 `status: verified`、`activated: false`、`tables`、`rows`、`revoked_sessions`。演练结束销毁临时数据库，不连接旧站或演练站的活动库，不登记恢复点，不执行切换。它只能证明本次归档满足这些数据库检查。真实迁移还需另行核对原凭据主密钥、业务文件、应用配置、增量写入、身份和回退计划。若旧站诊断为 `blocked` 且没有已保管的可信归档，请停止在诊断阶段。
