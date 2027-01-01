# 独立管理站跨节点部署

适用于新建独立站。离线包内的单机安装器、备份切换工具与本流程分开使用。这里的数据库是新建的独立管理库，不能指向原站或其他业务库。命令均从**已解包的归档根目录**执行，配置和清单放在归档目录外。

## 运行前提

- 独立命名空间，Linux amd64 工作节点至少三台（外部 PostgreSQL 模式至少两台），节点具备独立故障域和足够资源。API、网页各两个副本，按主机名强制分散。每个服务的 PDB 要求至少保留一个可用副本，只约束自愿驱逐。升级时逐个替换，单节点故障时暂缓发布。
- 管理站需要一个内网 HTTPS 域名和已有的冗余入口控制器，后端为同命名空间 `management-web:8080`。保留原始 Host 与 Origin，禁止代理自动重试写请求。仅允许入口访问网页、网页访问 `management-api:8000`、应用和初始化 Pod 访问数据库及 DNS，使用现场网络策略限制范围。清单不创建公网负载均衡器。
- 备份存储类必须提供跨节点共享、支持原子独占创建的 `ReadWriteMany` 卷（20 GiB）。卷根目录需允许 UID/GID `10001:10001` 写入，`backups/` 必须为该身份专有、权限 `0700`。初始化会检查目录。共享卷不是异地备份，数据库原生备份、密钥和共享卷另按现场策略保护。
- 受管模式使用 CloudNativePG 1.30 的 `postgresql.cnpg.io/v1`，需预装兼容 CRD 和高可用操作器，并向内网仓库导入受信的 **CloudNativePG 兼容 PostgreSQL 16** 运行镜像。三个实例各需独立的 20 GiB 块存储卷。同步要求任一台备库确认，启用 `failoverQuorum`。失去足够副本时写入或切换可能停止，禁止强制同时提升多个主库。
- 外部模式仅使用已启用自动切换、可验证 TLS、稳定 DNS 的单一 PostgreSQL 16 读写入口。DBA 先建立独立空库 `management`，由非超级用户 `manager` 拥有，允许创建表。外部主从复制、故障仲裁、备份与切换由已有数据库服务负责。

## 离线构建

先通过独立可信渠道验证归档摘要，再解包。构建机使用 Python 3.11+、Docker Engine 本地构建器，隔离外网，不挂载生产配置。包内 `images.tar` 没有标签；基础镜像分别用于 API、网页、一次性 PostgreSQL 客户端，不直接作为管理站应用镜像。以下操作只建立本机镜像：

```bash
python3 -B scripts/management_ha_images.py inspect
docker image load --input images.tar
python3 -B scripts/management_ha_images.py build
```

工具先核对 `files.json` 的完整文件集和哈希，再核对配置摘要或指向相同 Linux amd64 配置的 OCI 索引摘要。构建使用 `deploy/management/ha/Dockerfile.{api,init,web}`，不拉取新镜像、不运行安装命令。使用输出的三个本地标签，按现场制品流程将镜像导入内网仓库，并分别批准、记录各自**仓库清单摘要**。本机镜像 ID、基础镜像摘要和 `files.json` 摘要都不能代替部署摘要。构建不自动推送，已存在的同名输出标签不会被覆盖。

## 初始配置

现场先创建命名空间和镜像拉取配置。以下 Secret 由现有密钥系统投放到同一命名空间，禁止放进归档、配置文件或命令行。

| Secret | 键和用途 |
| --- | --- |
| `management-db-login` | `kubernetes.io/basic-auth`，`username` 必须为 `manager`，`password` 供数据库与客户端一致使用 |
| `management-db-ca` | `ca.crt`，受管模式由操作器生成，外部模式由 DBA 提供；Pod 只挂载这一项。证书必须覆盖读写服务 DNS |
| `management-vault` | `master`，原始 32 字节主密钥的标准 Base64 文本，两副本必须一致，单独保管；不可直接替换丢失旧密钥 |
| `management-bootstrap` | `password`，仅首次建站初始化 Job 的最后一步读取，临时密码满足 8 至 128 位、英文、数字和特殊字符；首次改密后撤销这个 Secret |

在归档外准备 `../site.json`。以下内容只示范字段，必须替换所有域名、存储类、镜像和摘要。仅支持 HTTPS 来源、完整镜像仓库名和 `@sha256:` 引用。

```json
{
  "namespace": "station",
  "origin": "https://station.example.test",
  "backup_storage_class": "shared-data",
  "images": {
    "api": "registry.example.test/station/api@sha256:1111111111111111111111111111111111111111111111111111111111111111",
    "web": "registry.example.test/station/web@sha256:2222222222222222222222222222222222222222222222222222222222222222",
    "init": "registry.example.test/station/init@sha256:3333333333333333333333333333333333333333333333333333333333333333"
  },
  "database": {
    "mode": "cnpg",
    "storage_class": "fast-block",
    "image": "registry.example.test/station/postgresql@sha256:4444444444444444444444444444444444444444444444444444444444444444"
  }
}
```

已有外部自动切换服务时，只替换 `database` 对象为 `{"mode":"external","rw_host":"primary.database.example.test","failover_confirmed":true}`。只有在 DBA 确认主备切换已生效后才能设置此标志。该模式不创建数据库集群资源。两种模式均要求 `sslmode=verify-full`、`target_session_attrs=read-write` 和受信 CA，使用 5432 端口。

## 分阶段交付

生成和重验只处理本地文件，要求新的输出目录。`check` 将输出与配置重新生成的三份清单逐字节比较，不能代替服务端准入验证。保留三份摘要和经批准的配置。

```bash
python3 -B scripts/management_ha.py render --config ../site.json --output ../station-manifests
python3 -B scripts/management_ha.py check --config ../site.json --output ../station-manifests
```

以下步骤由现场授权人员在已确认的目标上下文执行。将 `station` 替换为配置中的命名空间，各阶段检查成功后再继续，不能一次性对整个目录执行 `apply`。

```bash
kubectl apply --dry-run=server --validate=strict -f ../station-manifests/01-storage.json
kubectl apply -f ../station-manifests/01-storage.json
```

受管模式等待 `kubectl -n station wait --for=condition=Ready cluster.postgresql.cnpg.io/management-db --timeout=15m` 成功，确认 3 个实例分散且主库就绪，`management-db-rw` 服务、CA 和同步备库均可用。外部模式确认读写入口已就绪。存储类若使用 `WaitForFirstConsumer`，共享卷将在 Job 调度时绑定。

```bash
kubectl apply --dry-run=server --validate=strict -f ../station-manifests/02-init.json
kubectl apply -f ../station-manifests/02-init.json
kubectl -n station wait --for=condition=Complete job/management-bootstrap --timeout=11m
```

Job 先检查访问身份、空库、可写主库和备份目录，再用单事务 `pg_restore` 载入 `empty.dump`，最后核对版本 `20261231_61` 和 84 张表并创建初始 `admin`。禁止自动重试、清库或覆盖已有账号。失败时先保留现场并查明阶段；若表已导入而账号未创建，须由 DBA 核实未投入使用，再重新提供独立空库并按审批重新初始化。日常升级不重放初始化 Job。

```bash
kubectl apply --dry-run=server --validate=strict -f ../station-manifests/03-app.json
kubectl apply -f ../station-manifests/03-app.json
kubectl -n station rollout status deployment/management-api --timeout=5m
kubectl -n station rollout status deployment/management-web --timeout=5m
kubectl -n station get pods,services,pdb,pvc -o wide
```

两套服务启动、存活探针检查本地端口，就绪探针通过 `/api/health` 验证管理库可写和版本正确。只读或不可达时停止接收流量，避免以数据库故障触发应用循环重启。首次通过批准的 HTTPS 入口登录并改密，重新登录核对显示设置、业务目录和审计。

## 接管验收

独立站管理员可在「平台状态 → 高可用状态」读取本次响应副本、数据库事务可写状态、恢复模式和同步提交配置。副本编号随进程重启变化，不是节点名或在线副本总数。接口 `GET /api/v1/system/availability` 只向管理员提供当前数据库直接可见的流复制和同步备库数量。没有完整统计读取权限时显示“当前权限无法核验”，不会为看统计而修改业务账号权限。同步提交配置不证明备库已经追平。

交付前可先用 [PostgreSQL 16 同步切换演练](management-pg-drill.md) 在一次性数据库测量主库退出后已提交记录的保留和恢复写入。该步骤只测独立数据库，不能替代下面的应用或节点故障验收。

在隔离验收集群中记录各副本所在节点、读写主库、基准业务记录和时刻。按变更流程逐项演练应用副本退出、节点失效、主库切换，每次等副本与同步状态恢复再进行下一项。核查同一 HTTPS 地址恢复、会话和已确认写入保留、审计无重复、只有一个可写主库、备份可由其他节点复验。写入响应不明时先查记录，不自动重放。记录实际中断时间、确认写入差异、恢复时间和回切结果。

回退应用时使用前版经批准的网页及 API 镜像清单，先确认数据库兼容。保留数据库、共享卷、密钥和审计，不重建数据库、不删除 PVC、不重新运行初始化 Job。单机模拟、清单校验和离线镜像测试都不能证明现场跨节点故障切换，也不等同于 Kubernetes 整集群灾备恢复。

参考：CloudNativePG 1.30 的 [Cluster 与 ImageCatalog 字段](https://cloudnative-pg.io/docs/1.30/cloudnative-pg.v1/)、[访问应用数据库](https://cloudnative-pg.io/docs/1.30/applications/)、[同步复制](https://cloudnative-pg.io/docs/1.30/replication/)，以及 Kubernetes 的 [Deployment](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/)、[Pod 中断预算](https://kubernetes.io/docs/concepts/workloads/pods/disruptions/) 和 [探针](https://kubernetes.io/docs/concepts/configuration/liveness-readiness-startup-probes/)。
