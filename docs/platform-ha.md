# 综合站主备部署

有两种起点：已有高可用 PostgreSQL 16 和共享存储类时，按本页配置外置库。**需要同时创建数据库集群与共享卷**时，先按[主备基础设施新装](platform-ha-infra.md)执行 `sh install.sh ha-infra`，交接后从本页第 2 阶段继续，不重复申请共享卷。

在仓库根目录使用统一入口 `sh install.sh ha-render --config ../site.json --output ../ops-ha` 生成清单，`sh install.sh ha-check --config ../site.json --output ../ops-ha` 校验清单。命令不对集群执行写入，生成目标必须是新目录。

适用于新建综合站。使用原仓库 `backend/Dockerfile`、`frontend/Dockerfile` 构建的完整 Linux amd64 镜像。应用入口为 `src.main:app`，包含综合站的所有调度任务。此处的主备部署独立于单机 Compose、管理版和旧挂载站。

## 运行条件

- 独立 Kubernetes 命名空间、至少两个可调度的 Linux amd64 节点。两个前端同时服务，两个后端分别在不同节点运行，正常只有一个后端接收请求和执行调度。现有高可用 HTTPS 入口指向 `frontend:8080`，保留 Host、Origin 与 WebSocket 升级，不自动重试写操作。网络策略限制为入口访问前端、前端访问 `backend:8000`，后端按需访问 DNS、数据库及授权目标。
- DBA 提供一个独立、空的 PostgreSQL 16 数据库和非超级用户的专属属主，给出数据库 OID、主库读写 DNS 和 CA。使用 `verify-full`，证书匹配读写 DNS。只允许一个可写主库；数据库服务负责复制、仲裁、旧主隔离与读写地址切换。必须支持直连或全程绑定同一 PG 会话；不使用事务级连接池。仅接受应用迁移 `20261231_61`。
- 申请 20 GiB `ReadWriteMany` 卷，必须在不同节点间正确实现排他 `flock`、原子创建、同一文件身份和故障节点隔离。共享目录须允许 UID/GID `10001:10001` 独占写入，`backups/` 权限 `0700`。部署前在两个节点实测一方持锁时另一方不能成功，原持有者终止并被存储可靠隔离后才能再获锁。只支持本机锁或失联后可双写的存储不适用。不要删除或替换 `.platform-owner`。
- 现场密钥系统向同一命名空间投放下表中的 Secret。应用配置与清单不写入密钥。凭据主密钥、数据库原生归档和共享业务文件须独立备份。

| Secret | 键与用途 |
| --- | --- |
| `platform-db-login` | `password`，专属数据库用户的口令 |
| `platform-db-ca` | `ca.crt`，PEM 格式的数据库信任锚 |
| `platform-vault` | `master` 为随机 32 字节的标准 Base64 文本，`token` 为独立的高强度管理员令牌，至少 32 字符；两后端使用相同版本 |
| `platform-bootstrap` | `password`，首次创建 `admin`，8 至 128 位，含英文、数字及特殊字符。完成首次改密后撤销此 Secret |

## 生成与检查

从仓库根目录用 Python 3.11+ 操作。外置库按下例准备站外 `site.json`；受管库直接使用 `ha-infra handoff` 交付的文件。镜像须使用内网仓库批准的清单摘要。两个布尔项只能在独立验证过数据库切换和跨节点文件锁后设为 `true`。

```json
{
  "namespace": "ops-ha",
  "origin": "https://ops.example.test",
  "storage_class": "rwx-locks",
  "storage_locking_confirmed": true,
  "images": {
    "backend": "registry.example.test/ops/backend@sha256:1111111111111111111111111111111111111111111111111111111111111111",
    "frontend": "registry.example.test/ops/frontend@sha256:2222222222222222222222222222222222222222222222222222222222222222"
  },
  "database": {
    "rw_host": "primary.pg.example.test",
    "port": 5432,
    "database": "site_ha",
    "user": "site_owner",
    "database_oid": 17001,
    "failover_confirmed": true
  }
}
```

```sh
python3 -B scripts/platform_ha.py render --config ../site.json --output ../ops-ha
python3 -B scripts/platform_ha.py check --config ../site.json --output ../ops-ha
```

`render` 只写入新的输出目录，`check` 逐字节比对全部文件，两者均不访问集群。清单包括只读的应用启动脚本和 Nginx 配置。变更脚本或前端代理规则后需重新生成、审核并记录清单摘要。外置库生成 3 份，`ha-infra` 交接的受管库只生成第 2、3 阶段，数据库登录和 CA 由操作器生成。

## 分阶段启用

由获授权的现场人员确认 Kubernetes 上下文、命名空间、镜像拉取权限、上述 Secret 与入口策略后逐步执行。各阶段先运行服务器预检，核对成功后再应用，不要整体应用目录。

```sh
# 第 1 阶段仅限外置库，ha-infra 已创建共享卷，请跳过这两行
kubectl apply --dry-run=server --validate=strict -f ../ops-ha/01-storage.json
kubectl apply -f ../ops-ha/01-storage.json
# 第 2 阶段
kubectl apply --dry-run=server --validate=strict -f ../ops-ha/02-init.json
kubectl apply -f ../ops-ha/02-init.json
kubectl -n ops-ha wait --for=condition=Complete job/platform-init --timeout=16m
```

初始化任务先检查专属空库、TLS、角色、OID、共享目录和迁移版本，再执行 Alembic、创建初始管理员和独占权标记。失败时保留错误记录，先核实空库、卷权限及迁移状态，不自动重试或覆盖已有数据。日常重启、升级和回退都不重放初始化。

```sh
kubectl apply --dry-run=server --validate=strict -f ../ops-ha/03-app.json
kubectl apply -f ../ops-ha/03-app.json
kubectl -n ops-ha rollout status deployment/frontend --timeout=5m
kubectl -n ops-ha get pods,pdb,pvc,svc -o wide
kubectl -n ops-ha get endpointslices -l kubernetes.io/service-name=backend -o yaml
```

预期 `frontend` 两个 Pod 都就绪。`backend-0`、`backend-1` 均处于 Running，**仅一个就绪**，另一个日志为 `Waiting for exclusive platform ownership.`。`backend` 的就绪端点只有一个。两个后端都就绪或长期无就绪端点都需排查。不要把等待 StatefulSet 全部就绪当作成功条件。首次登录立即改密，核对业务数据、审计和各项调度。

## 接管与验收

守护进程是容器内 PID 1，先尝试共享文件锁，再获取 PostgreSQL 会话锁。确认当前可写、TLS、数据库身份、版本和锁归属后，才启动一份完整应用。子进程继承锁描述符。守护进程每轮等待两秒，数据库心跳最多等待六秒；锁丢失、连接异常或心跳超时会终止应用进程组并退出。备机在两把锁都可用后接管。健康检查持续异常也会触发停服。以上间隔不等于恢复时间承诺。

在隔离验收集群单独演练主应用退出、节点失联、数据库切换、共享存储故障。记录接管前后就绪端点、同一 HTTPS 地址的恢复时间、已确认写入、作业和审计，确保旧主已隔离且无并行调度。WebSocket 和终端会断开，须重新建立；不自动重放结果未知的操作。外部系统可能已经接受在途任务，接管后先核对执行记录。锁或存储状态不明时保持停写，禁止强删旧 Pod、手动解锁或另起普通后端。

后端使用 `OnDelete`。维护窗口核对数据库兼容性并独立备份后，先更新清单和备用实例，确认备用处于等待状态，再有序停止原主、检查唯一就绪端点和后台任务。应用回退同样使用此前批准的 `03-app.json`，保留数据库、卷与密钥。PDB 只约束自愿驱逐，不能保证节点故障期间无中断。

## 本地复验

已有 Docker、测试依赖以及缓存的综合站后端镜像和 `postgres:16-alpine` 时，可在独立测试机运行：

```sh
python3 -m pytest -q backend/tests/test_platform_ha.py backend/tests/test_platform_ha_runtime.py
OPS_TEST_HA_IMAGE=local/ops-qa163:api-linux python3 -m pytest -q backend/tests/test_platform_ha_docker.py
```

后一条命令使用临时内部网络、测试证书、独立空库、共享卷和两份后端。它终止测试主应用持锁的 PG 会话，验证旧主退出和备机接管。它不验证跨节点存储隔离、Kubernetes 调度、外部 PostgreSQL 主从切换或真实 HTTPS 入口。
