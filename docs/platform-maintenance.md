# 综合站源码安装与维护

在 Linux amd64 应用主机上以管理员身份进入完整、受信任的 Git 工作树。需要 Python 3.11+、本机 Docker Engine、Compose v2（支持 `up --wait`）。首次安装和升级从源码构建，需要能获取依赖。根目录 `install.sh` 为文本入口，不能脱离仓库单独安装。以下命令不接管其他 Compose 站点或离线包安装的站点。

## 安装与版本

```sh
sh install.sh
```

交互选择 1 单机或 2 多机。默认监听 `127.0.0.1:18163`，需要局域网访问时指定本机私网地址。单机后端使用内部网络；多机使用独立的外部 PostgreSQL 16，配置见[多机准备](unified-setup.md#多机准备)。首次使用 `admin` 与新目录 `initial-login.txt` 内的临时口令登录，按提示改密。安装目录由管理员独占，保留其中的配置、密钥和状态。

```sh
SITE=/opt/ops-new
sh install.sh status --home "$SITE"
sh install.sh versions --home "$SITE"
```

`status` 检查容器、镜像、健康和 HTTP 响应；`versions` 返回项目名 `project`、安装阶段、已装应用指纹 `installed` 和工作树指纹 `available`。历史源码站可能显示 `legacy`。指纹比对本地前后端文件，脚本不自动拉取 GitHub。用 `git status --short` 确认源码干净，核对仓库与分支后用 `git pull --ff-only` 更新，再执行 `versions`。请将下列变量替换为所选站点返回的完整值。

```sh
PROJECT='替换为 project'
RELEASE='替换为 available'
sh install.sh upgrade --home "$SITE" --confirm "$PROJECT" --target "$RELEASE"
sh install.sh status --home "$SITE"
```

升级先构建前后端，再核对当前库和目标迁移均为 `20261231_61`。单机跨版本需要按下文指定来源。选择维护窗口、暂停入口写入并确认作业空闲。服务切换会短暂中断；同版本启动检查失败时脚本尝试恢复旧配置和镜像。升级前后分别保留独立备份，验收登录、权限和业务记录。禁止清理仍需使用的旧镜像。

需要回退应用时，重新读取 `versions` 的 `rollback` 编号。只保留直接前一版引用；回退应用不回退数据库内容。

```sh
ROLLBACK='替换为 rollback'
sh install.sh rollback --home "$SITE" --confirm "$PROJECT" --target "$ROLLBACK"
```

## 保留数据卸载和重装

```sh
sh install.sh uninstall --home "$SITE" --confirm "$PROJECT"
sh install.sh versions --home "$SITE"
```

状态为 `detached` 时，容器已移除，原卷、镜像和安装目录仍需保留。此时 `status` 无法检查运行服务。重装使用同一个路径、项目、镜像和配置，卷缺失时会拒绝继续。外置数据库须由数据库管理员保证可用。

```sh
sh install.sh reinstall --home "$SITE" --confirm "$PROJECT"
sh install.sh status --home "$SITE"
```

## 单机数据库恢复

只适用于同一源码站的本地 PostgreSQL 16。多机外置库由数据库管理员备份与恢复。执行前阅读[原生恢复点与保管要求](platform-snapshot.md)。网页 `.aiops` 加密备份不能用作本流程的数据库转储。先确认维护窗口、可用管理员、空间、独立的配置和文件备份。备份、切换与回切会短暂停止应用；恢复准备在独立空卷上执行。

### 网页申请

管理员在设置的「PostgreSQL 原生恢复」区按操作输入 `backup` 或完整目标编号。每次只申请一个动作，有效期 30 分钟。网页没有 Docker 权限。主机运维人员先核对申请人、动作、目标和时间：

```sh
sh install.sh recovery --home "$SITE"
```

`requested` 为 `null` 表示没有待执行申请。核对无误后使用本次 `revision` 执行，过期、已失效或决定放弃的申请改用 `cancel`，两者只选一个。`apply` 会重新核验管理员权限和审计记录。每次操作后重新读取状态，不重放旧请求。

```sh
REV='替换为本次 revision'
sh install.sh apply --home "$SITE" --confirm "$PROJECT" --target "$REV"
```

```sh
sh install.sh cancel --home "$SITE" --confirm "$PROJECT" --target "$REV"
```

### 主机直接操作

没有待处理网页申请时，可直接从主机逐步执行。每次操作后用 `recovery` 复查状态和下一步编号。请勿连续自动运行下面的各步。

| 维护动作 | 在 `sh install.sh` 后使用的参数 | 结果 |
| --- | --- | --- |
| 备份 | `backup --home "$SITE" --confirm "$PROJECT"` | 记录 `point` 和 `manifest_sha256`；文件在安装目录同级的 `<project>-snapshots/<point>/` |
| 准备恢复 | `restore --home "$SITE" --confirm "$PROJECT" --target "$POINT"` | `POINT` 取 `points` 中的完整 `id`；校验通过后返回 `candidate`，当前库继续使用 |
| 切换 | `switch --home "$SITE" --confirm "$PROJECT" --target "$CANDIDATE"` | 使用 `candidate` 编号，保留原库并返回 `previous` |
| 回切 | `revert --home "$SITE" --confirm "$PROJECT" --target "$PREVIOUS"` | 使用 `previous` 编号重新启用原库，保留另一卷 |
| 结束候选或回切窗口 | `retain --home "$SITE" --confirm "$PROJECT" --target "$ID"` | 使用 `candidate` 或 `previous` 编号，保留卷并解除对应的快捷切换引用 |

切换前核对两端写入差异。切换和回切都不会合并新写入；完成后重新登录，验证业务记录、权限及应用文件。恢复点按活动卷显示，换卷后可能暂时为空。最多登记 512 个恢复点；脚本不自动删除卷或备份。

## 中断处理

维护操作持有目录锁。若提示有在途任务，待任务结束后重新检查。若连接中断，先核对服务与安装目录的 `maintenance.jsonl`。只有提示存在未完成操作且操作者已退出时才执行：

```sh
sh install.sh recover --home "$SITE" --confirm "$PROJECT"
sh install.sh versions --home "$SITE"
```

保留 `maintenance-pending.json` 供脚本恢复。数据库切换在允许应用写入前出错会恢复原库；一旦写入可能已开始，恢复将继续使用选定库。状态为 `ready` 时用 `status` 确认健康，单机再检查 `recovery`。原申请失效时先核对结果，再取消旧申请。不要手改状态、覆盖原卷或重复提交。

## 跨版本升级

仅限单机模式的源码安装站。支持 `20261120_57`、`20261230_58`、`20261230_59`、`20261231_60` 到 `20261231_61` 的新增表迁移。使用当前主机上已核验的数据库结构版本，不要猜测。若已有候选库或待回切原库，先处理对应维护窗口。确认独立备份可读、原凭据主密钥妥善保管，并预留转储和第二个数据库卷的空间。

```sh
sh install.sh versions --home "$SITE"
sh install.sh upgrade --home "$SITE" --confirm "$PROJECT" --target "$RELEASE" --from-schema 20261231_60
sh install.sh status --home "$SITE"
```

示例仅适用于原库确实为 60 的站点。程序停止应用写入，在独立空卷还原副本，对照原有数据、序列及记录数，执行候选镜像的增表迁移。成功后撤销候选库原登录会话、切换到新卷，保留原卷。升级后检查结构版本、业务记录和应用文件。跨版本时旧镜像不能直接运行在新库之上，因此不提供旧版快捷回退；原卷保留供单独恢复。外置库的结构变更需由 DBA 另行执行。

## 外置 PostgreSQL 16 备份与恢复验证

仅用于 `multi` 源码站。由主机管理员在本地准备受信任的 PostgreSQL 16 客户端镜像，并通过 `docker image inspect` 核对它的完整镜像 ID。源库、目标库都要有可验证的 TLS 证书、专属非超级用户和独立数据库；目标库名和用户名均须不同。确保没有其他连接、应用或定时任务会使用目标库，保持隔离，禁止流量切入。目标配置沿用[多机配置格式](unified-setup.md#多机准备)，包含独立核对过的库 OID，文件权限 `0600`。

```sh
PG_IMAGE='sha256:替换为完整镜像摘要'
sh install.sh external-backup --home "$SITE" --confirm "$PROJECT" --client-image "$PG_IMAGE"
sh install.sh external-points --home "$SITE"
```

备份进入停写窗口。`<project>-snapshots/<id>/` 中的归档与清单应按[恢复点保管要求](platform-snapshot.md)保存。`external-points` 只列本站登记的外置恢复点。不要把这些文件、数据库配置或站点密钥提交到 Git。

```sh
POINT='替换为外置恢复点 id'
sh install.sh external-restore --home "$SITE" --confirm "$PROJECT" --client-image "$PG_IMAGE" \
  --target "$POINT" --db-config /etc/ops/restore.json --db-ca /etc/ops/restore-ca.pem
```

恢复后核对版本、行数、内容、序列及索引，再撤销副本登录会话。`status=verified`、`activated=false` 表示还原和验证已完成，当前应用仍连接源库。若验证失败，保持目标隔离并检查结果，禁止重复写入已非空的目标。正式切换还需 DBA 复核新写入、应用配置及数据卷一致性。

其他部署方式：[后端网络、旧站识别及备份](source-lifecycle.md) · [综合站主备部署](platform-ha.md)。
