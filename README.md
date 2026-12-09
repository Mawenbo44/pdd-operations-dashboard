# 拼多多多店经营看板

云端运行的店铺经营看板。管理员登录后可扫码绑定店铺，查看交易、商品/SKU、推广、订单与按日经营利润。店铺页面可通过“退出当前店铺”返回店铺列表。

## 目录

- work/ 和 outputs/pdd-local.py 包含看板、采集、利润计算和店铺绑定源码。
- deploy/login/ 包含管理登录页与认证服务。
- deploy/systemd/、deploy/nginx/ 和 deploy/pdd-desktop 对应生产服务和反向代理配置。
- start-linux.sh 和 README.txt 记录早期 Linux 图形会话启动方式。

部署到新主机时，需要配置域名、TLS、运行用户、Python 环境、浏览器和认证文件。生产配置中的绝对路径以现有服务器为准。源码包不包含运行数据库或认证文件。
