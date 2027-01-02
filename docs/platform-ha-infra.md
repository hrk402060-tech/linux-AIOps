# 主备基础设施新装

适用于**全新综合站**。已有 PostgreSQL 高可用读写入口可直接按[综合站主备部署](platform-ha.md)部署；普通单机或应用与外置数据库分开的双机站，仍使用 `sh install.sh` 菜单 1、2。此处是在 Kubernetes 上为综合站同时申请主备数据库和共享文件卷的独立路径。

## 现场条件

- 运维机装有 Python 3.11+、兼容目标集群的 [kubectl](https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/) 和完整仓库。只使用可信的本地 kubeconfig、确定的上下文和新建的专用命名空间。命名空间内不应有其他工作负载、服务或 PVC。所有步骤用同一个受控账号和上下文，确认后不更换配置或重建命名空间。
- 至少三个可调度的 Linux amd64 节点。先由集群管理员安装支持 `postgresql.cnpg.io/v1` 的 [CloudNativePG 1.30](https://cloudnative-pg.io/docs/1.30/) 操作器及 CRD，确认控制器和准入服务健康。备好经审批的兼容 PostgreSQL 16 容器镜像和综合站前后端镜像；三个镜像均按仓库摘要固定，相关命名空间和节点能拉取。
- 集群需要可动态供给的数据库存储类（每个实例独立 20 GiB）和支持 `ReadWriteMany`、`Filesystem`、`Immediate` 的共享存储类（20 GiB）。后者须支持跨节点排他 `flock`、原子创建、故障节点隔离，允许 UID/GID `10001:10001` 创建专属目录。安装工具申请卷，不安装 CSI 驱动、搭建存储服务器或配置外部负载均衡。
- 权限包括读取指定命名空间、两个 StorageClass、查询命名空间内工作负载与服务、检查同名数据库 Secret 是否存在，创建和读取 ImageCatalog、Cluster、PVC。`status` 和 `handoff` 只读命名空间与上述三个对象。SQL 验收和故障演练另由 DBA、存储管理员按现场权限完成。

## 1. 生成和审核

以下命令在 Linux 仓库根目录运行。把 `KCFG` 和 `CTX` 换成实际受信值，确认获得的是新命名空间的 UID。后续示例都使用 `ops-ha`。

```sh
umask 077
KCFG=/etc/ops/approved-kubeconfig
CTX=ops-cluster
kubectl --kubeconfig "$KCFG" --context "$CTX" get namespace ops-ha -o jsonpath='{.metadata.uid}{"\n"}'
kubectl --kubeconfig "$KCFG" --context "$CTX" get storageclass
```

在站外受限目录准备 `../infra.json`，替换所有示例值。`context` 必须与 `CTX` 一致，`namespace_uid` 使用上面的返回值。不要填写数据库口令、证书或集群令牌。

```json
{
  "namespace": "ops-ha",
  "namespace_uid": "11111111-1111-4111-8111-111111111111",
  "context": "ops-cluster",
  "origin": "https://ops.example.test",
  "storage_class": "rwx-locks",
  "database_storage_class": "fast-block",
  "images": {
    "frontend": "registry.example.test/ops/web@sha256:1111111111111111111111111111111111111111111111111111111111111111",
    "backend": "registry.example.test/ops/api@sha256:2222222222222222222222222222222222222222222222222222222222222222",
    "postgres": "registry.example.test/ops/pg16@sha256:3333333333333333333333333333333333333333333333333333333333333333"
  }
}
```

```sh
sh install.sh ha-infra render --config ../infra.json --output ../infra-plan
sh install.sh ha-infra check --config ../infra.json --output ../infra-plan
sh install.sh ha-infra preflight --config ../infra.json --output ../infra-plan --kubeconfig "$KCFG"
```

`render` 要求输出目录不存在。前两条命令离线运行，核对 `../infra-plan/infra.json` 和输出的 `plan_sha256`。第三条命令检查上下文中的命名空间 UID、两个存储类、冲突和服务端创建预演，不创建资源。预演通过不代表有足够容量、数据库可用或共享文件锁有效。

## 2. 新建及检查

只在独立审核清单和目标后，将 `PIN` 替换为核准的 `plan_sha256`。回执文件必须是计划目录以外的新路径。

```sh
PIN='替换为已核准的64位摘要'
sh install.sh ha-infra create --config ../infra.json --output ../infra-plan \
  --kubeconfig "$KCFG" --receipt ../infra-receipt.jsonl --confirm "$PIN"
sh install.sh ha-infra status --config ../infra.json --output ../infra-plan \
  --kubeconfig "$KCFG" --receipt ../infra-receipt.jsonl
```

只有 `create` 会写入集群。它再次预检，然后依次新建 `ImageCatalog/platform-pg16`、`PersistentVolumeClaim/platform-storage` 和 `Cluster/platform-db`，每次提交前重新核对命名空间身份。数据库使用三个分散到不同节点的实例，要求至少一台同步备库确认，开启故障切换仲裁。操作器自动生成 `platform-db-app`（应用账号）和 `platform-db-ca`（信任锚）；应用只引用口令和 `ca.crt`。避免在终端输出 Secret 全文。

`created` 表示创建请求成功；`status` 核对回执和实际 UID，`provisioning` 表示仍在准备。仅当三实例就绪、主实例与目标一致、读写服务正确、共享卷绑定且为 RWX 时显示 `provisioned`。核对 `database_ready`、`ready_instances`、`storage_bound`。**状态查询退出 0 只表示查询成功**。请检查 `phase`；上述状态均不意味着已启用应用、验证过故障切换或完成备份。

超时、冲突、回执缺行、资源变更时停止。不要删除回执、直接重复 `create` 或强制接管同名对象。逐一核对 `infra-receipt.jsonl`、集群审计和以下只读结果。命令超时的对象可能已存在，回执仅记录收到了创建结果的对象。备份、清理或保留需按现场存储回收和数据库保管策略单独决定；工具不会自动删除资源。

```sh
kubectl --kubeconfig "$KCFG" --context "$CTX" -n ops-ha get imagecatalogs.postgresql.cnpg.io,clusters.postgresql.cnpg.io,pvc,pods,svc -o wide
kubectl --kubeconfig "$KCFG" --context "$CTX" -n ops-ha get events --sort-by=.metadata.creationTimestamp
```

## 3. 交接与应用上线

1. DBA 从受信客户端连接 `platform-db-rw.ops-ha.svc:5432`，校验 TLS 证书，核实数据库及属主均为 `platform_site`。在独立管理连接运行 `SELECT oid FROM pg_database WHERE datname = 'platform_site';` 记录真实 OID。在获准的新环境检查同步复制、故障切换、旧主隔离和已确认写入，再确认应用库为空并断开测试会话。
2. 存储管理员在两个节点挂载本次新卷，以应用身份实测跨节点锁、独占创建、故障隔离及重新获锁；核实该身份可以创建 `0700` 私有目录。清理测试文件并卸载。不满足任一条件时不要继续。
3. 保留验收证据，填写已核验的 `OID` 数值。下列两个 `--verified-*` 参数是明确的人工确认，不会代替上述实测。`handoff` 再读现场，写出新的非敏感应用配置，不启动应用。

```sh
OID='替换为真实数据库OID'
sh install.sh ha-infra handoff --config ../infra.json --output ../infra-plan \
  --kubeconfig "$KCFG" --receipt ../infra-receipt.jsonl --database-oid "$OID" \
  --verified-failover --verified-locking --destination ../site.json
sh install.sh ha-render --config ../site.json --output ../ops-ha
sh install.sh ha-check --config ../site.json --output ../ops-ha
```

交由现场密钥系统配置 `platform-vault` 和 `platform-bootstrap`，不要重新投放或覆盖受管库口令和 CA。再次核对同一集群和原始命名空间 UID，确认入口、网络策略和备份方案。按照[主备应用第 2、3 阶段](platform-ha.md#分阶段启用)执行，每条 `kubectl` 均加 `--kubeconfig "$KCFG" --context "$CTX"`，不要再次申请共享卷。初始化任务还会验证数据库 OID、空库、TLS 和账号权限。上线验收仍需检测应用主备接管、可登录性、作业与审计。
