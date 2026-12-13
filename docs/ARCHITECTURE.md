# 架构与迁移顺序

基线为 191ac83。以下描述来自仓库源码，线上实际配置需在发布前核对。

## 当前调用链

1. deploy/nginx/site.conf 经 deploy/login/auth.py 校验会话，将业务请求转给 work/native_web.py。deploy/systemd 管理登录、图形会话和 Web 服务。start-linux.sh 是早期启动路径。
2. native_web.py 处理店铺列表、绑定和 /shop/{id}/ 路由。web_binding.py 与 bind_stream.py 支持交互绑定。account_manager.py 管理 work/accounts/registry.db 和各账号目录，open_account 可能启动店铺进程。
3. work/serve_dashboard.py 提供单店页面、/today/data、/profit/data、/profit/save、/status 和三种同步入口。同步状态与锁在进程内，不能直接当作跨进程任务队列。
4. outputs/pdd-local.py 根据 PDD_ACCOUNT_DIR 选择 pdd.db，默认目录为 work/live-data。采集代码位于 work/skills/pdd-sync-shop/scripts、collect_details.py、quick_sync.py 和 profit_collect.py。profit_refresh.py 与 profit_import.py 负责报表更新和导入。
5. dashboard_details.py 将 SQLite 明细嵌入 HTML，dashboard_details.html 处理筛选和汇总。today_profit.py 计算今日估算。profit_store.py 提供历史明细和费用维护，profit.html 还承担历史计算。手机端不应下载全量订单复算。

## 第一阶段边界

独立 FastAPI → 只读注册表 → 已绑定账号的 pdd.db。只覆盖 registry.db 中的店铺，未注册的默认目录不参与。既有 Web、认证、采集、进程和数据库结构不变。account_manager.db 会建目录和表，profit_store.connect 会设置日志模式并建表或补列，故新查询不调用它们。

## 后续顺序与验收

1. 在脱敏副本核对店铺范围和今日字段。完成用户认证、按店授权、跨用户隔离测试及采集并发读写测试后，才考虑代理接入。记录查询延迟和采集锁等待，与无 API 的基线比较。
2. 将 today_profit.snapshot 的计算抽为显式接收连接、店铺、业务日期的函数，保留原入口。逐店比对后再做多店总览。历史利润先核对 profit.html 的费用、退货和报表覆盖逻辑。
3. Web 按页面逐个切换，保留旧数据源开关。Flutter 先接店铺和今日概览。出现差异先切回旧页面并停新进程。首期无需数据库回滚。
4. 写操作单独设计授权、幂等和审计。同步任务先解决同店互斥、失败恢复、进度持久化，再接入新入口。按实际锁等待与数据量决定是否迁移数据库。
