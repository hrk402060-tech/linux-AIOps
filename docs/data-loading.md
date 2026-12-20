# 页面数据与状态

导航只改变当前视图，不等待接口返回。首次进入时保留标题、筛选、导航和可用操作。主列表与辅助选项各自订阅、各自重试，任何一块失败都不应阻塞其他区域。

## 新增页面

在 `src/api` 中用 `apiFetch` 和 `parseApiResponse` 编写有超时的读取函数。页面使用 `useResource` 或已封装它的钩子。以下是现有资产列表的简化示例。

```tsx
const [lifecycle, setLifecycle] = usePageState('assets:lifecycle', 'active');
const list = useResource(['assets', lifecycle], signal => getAssets(lifecycle, signal), {
  enabled: canReadAssets,
  pollMs: 60_000,
});
```

1. 查询键以资源域开头，补齐对象、查询、排序、分页和视图投影。相同键必须返回相同结构，禁止将敏感内容与公开摘要共用键。共享查询直接复用已有钩子或键。`enabled` 取决于实际权限和区域是否需要数据。
2. `data === undefined` 表示没有可用结果。仅 `loading` 时在该区显示骨架。真实的零和空数组按成功结果展示。`refreshing` 期间保持内容、交互和草稿。通过 `ResourceFailure` 显示错误与重试，传入 `retained={list.data !== undefined}` 和 `refresh={list.refresh}`。
3. 用 `usePageState` 保存非敏感筛选、页码、展开标识。显式搜索或深链用 `null` 跳过普通状态恢复。`usePagePosition` 恢复滚动，用户主动滚动或操作即停止自动定位。不在页面状态中存储凭据、证据、对话、授权结果或编辑提交载荷。
4. 写请求通过 `apiFetch` 单独提交。成功后按 `api/queryPolicy.ts` 标记受影响的查询，活跃查询重新读取，未挂载查询在下次使用时校验。默认覆盖同名资源域、总览与审计，跨域依赖在 `views` 中声明。若使用权威写入结果局部修订，应检查会话代和记录版本。写入权限和版本冲突始终由服务端裁定。
5. 只有已评审的安全读取可加入 `hooks/navigationData.ts`。菜单悬停或聚焦时按权限和网络状况选择预取，最多两个不同页面并发，离线、后台、省流量和 2G 时跳过。预取和实际渲染使用同一个键。通过 `readPageState` 读取上次已应用的生命周期、查询或分页。告警上次停在其他标签时跳过活动列表预取。
6. 在保留原页面的设置等视图中用 `ResourceVisibility.Provider` 标记隐藏范围。保留订阅和输入状态，暂停轮询、主动校验及写后刷新。恢复显示时合并待校验请求。专用定时器要检查 `useViewVisible()`、文档可见性、网络和在途请求。
7. 设置草稿使用 `useSettingsDraft`，开始编辑时固定原始版本，保存成功后使用接口返回值。授权冲突保留草稿，撤权时清除对应区域。新密码、密钥等只留在当前表单，不写入共享状态。配置审计只在主动打开时读取。

## 页面代码

终端、运维助手、Kubernetes 管理、用户与授权、系统设置和使用文档通过 `components/deferredPage.tsx` 按需加载。加载中显示该页标题和局部骨架，失败提供重试。设置页在模块尚未下载时也能返回。模块缓存只保存组件代码，不持有用户数据。终端实时会话、集群采集快照和审批等沿用专用校验。

## 时效与隔离

| 数据 | 新鲜期 | 最长复用 | 主动校验 |
| --- | --- | --- | --- |
| 一般列表 | 15 秒 | 5 分钟 | 返回、聚焦、联网、临近到期 |
| 综合总览 | 15 秒 | 60 秒 | 可见时每 30 秒 |
| 活动告警 | 10 秒 | 60 秒 | 可见时每 30 秒 |
| 审计日志 | 5 秒 | 30 秒 | 可见时每 20 秒 |
| 敏感管理视图 | 按视图限定 | 最后一个订阅者离开时丢弃 | 禁止预取 |

缓存只在当前标签页内存中复用。身份、角色、授权修订、资产范围或权限集合变化时重置。401 失效会话，受管查询返回 403 时清除对应域，404 或 410 清除当前查询，迟到响应不能回填。临时网络故障允许在有效期内显示已确认数据，不延长有效期。断网首次进入显示局部错误，重新联网后自动校验。登录与权限确认独立于普通内容缓存。

查询按键合并在途请求。完整结果按 `id` 和字段复用未改变的记录，顺序和删除以服务端为准。容量超过 64 个键时优先淘汰未订阅项，页面状态最多 160 项。需要离开时取消的查询传 `cancelOnUnmount`，仅限当前视图的数据传 `volatile`，并把取消信号传到请求端。

## 首次传输

HTTP 与 HTTPS 站点在 `/assets/` 下对支持 gzip 的客户端动态压缩至少 1 KiB 的 JS 和 CSS，压缩级别为 5。`Vary: Accept-Encoding` 区分不同编码。未启用 gzip 的客户端仍可取得原文件。登录、API 和终端代理沿用原有配置。

验收时打开浏览器网络面板，禁用缓存后重新加载登录页，检查主脚本、登录脚本和样式表的 `Content-Encoding` 及传输大小。随后使用同一编码的 `ETag` 发起 `If-None-Match` 请求，文件未变时应得到 `304` 和空正文。压缩响应可使用弱 ETag。单文件挂载配置的环境需确认容器内实际配置与候选文件一致，再执行 `nginx -t` 和重载。

## 验收

在 `frontend` 执行 `pnpm check:reads`、`node --test scripts/check-page-reads.cases.mjs` 和 `pnpm build`。构建按语法检查 `src/pages`、`src/components` 和 `src/hooks` 中的常见直接读取。登录、实时会话、专用详情和审批等存量例外按文件、函数和次数限定。动态导入和自定义请求仍需人工评审。

页面测试应覆盖无缓存、请求挂起时回切、真实零、单区失败、重试和草稿保留。参见 `src/App.slow-navigation.test.tsx`。身份切换、乱序响应、写入同步、到期和回收见 `src/hooks/useResource.test.tsx` 与 `src/hooks/resourceBoundaries.test.tsx`。真实浏览器首帧和服务端耗时需在对应环境独立测量。

构建后从仓库根目录运行 `node scripts/verify_navigation_data.mjs`。使用支持原生读取 TypeScript 的 Node 版本（本次使用 Node 24）、Playwright 和 Chromium。可以通过 `PLAYWRIGHT_MODULE`、`CHROMIUM_PATH` 指定本地安装位置。脚本在浏览器中拦截请求，仅用构建产物和测试数据，检查首屏脚本、预取合并、首载、慢刷新回切首帧、滚动、503 和重试。另验证设置代码或数据挂起时返回、断网重连、真实空列表和撤权。`node scripts/verify_workspace_visual.mjs` 覆盖 1440、1024 和 390 像素宽度下的导航与布局。
