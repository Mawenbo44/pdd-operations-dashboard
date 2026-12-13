# 架构与迁移顺序

基线为 fix/daily-reconciliation 的 0983200。main 的 191ac83 是较早归档，缺少工作空间等结构。这里描述仓库源码，线上实际部署版本待核对。

## 当前调用链

1. deploy/nginx/site.conf 经 deploy/login/auth.py 校验会话。members.py 管理成员。work/native_web.py 按工作空间和 owner、operator、viewer 角色处理请求。/desk 是工作台，/accounts/overview 提供多店概览，/accounts/manage 管理绑定。已有 Web 端无需切换接口。
2. work/account_manager.py 管理 work/accounts/registry.db，账号对应独立目录和 pdd.db。web_binding.py、bind_stream.py 支持绑定。open_account 可能启动进程，db 可能迁移旧注册表。查询不能直接调用这两个函数。
3. work/serve_dashboard.py 保留单店页面、今日和历史数据、费用及同步入口。outputs/pdd-local.py 负责命令分派。deploy/systemd 下还有日报、补采、复核和备份任务，新增接口不另设定时器。
4. collect_details.py、detail_store.py 管理明细和覆盖记录。增量与报表链路包括 incremental_collect.py、quick_sync.py、profit_refresh.py、profit_import.py。排查缺数先核对 detail_coverage 和采集记录，不能仅看绑定状态。
5. dashboard_details.py 生成看板数据。business_ledger.py、incremental_profit.py、profit_calc.py、today_profit.py 等处理账目和核算。成本版本见 cost_book.py，售后见 aftercare.py。新增经营指标先复用已验证的计算函数，避免移动端下载订单重新计算。

## 首期边界

独立 FastAPI → 显式指定工作空间 → 只读 registry.db → 对应账号 pdd.db 的 detail_coverage。未注册的默认目录不参与。查询采用 mode=ro 与 query_only，锁等待为 200 毫秒。只读连接仍可能短暂持有读锁。生产进程不导入本服务，原有依赖、部署配置和路由不变。

## 后续顺序与验收

1. 用脱敏副本对比工作台和新接口的店铺范围、采集状态。完成成员认证、角色授权、跨空间测试与采集并发压测后，才考虑接入网关。观察采集耗时和锁等待相对基线的变化。
2. 复用 /accounts/overview 对应的业务查询，拆出无写入副作用的单店、单日结果，再聚合多店。逐字段比对昨日、今日、跨日退款、调价、来源缺失等场景。
3. Web 按页面逐个切换，保留旧数据源开关。Flutter 先接店铺和概览。出现差异切回旧页面并停新进程。首期无需数据库回滚。
4. 写操作单独设计授权、幂等和审计。同步先验证同店互斥、失败恢复与现有定时任务兼容性。根据实际锁等待与数据量决定是否迁移数据库。
