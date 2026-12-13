# 统一 API 首期试用

此版基于 fix/daily-reconciliation 的工作空间结构。仅在隔离环境使用脱敏副本，不接生产网关。未配置时不会自动启动。每个进程绑定一个工作空间，独立令牌只用于本地验证，不能替代成员登录、角色授权或直接打包到手机。

## 本地验证

在仓库根目录、独立 Python 3.12 虚拟环境中执行以下命令。

```sh
python -m pip install -r backend/requirements-test.txt
python -m unittest discover -s backend/tests -v
```

本地启动示例（Linux）。先将 PDD_API_ACCOUNTS 指向包含 registry.db 和各账号子目录的脱敏副本，确保副本与原库分离。

```sh
export PDD_API_ACCOUNTS=/tmp/pdd-demo/accounts
export PDD_API_WORKSPACE=primary
export PDD_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python -m uvicorn backend.api:create_app --factory --host 127.0.0.1 --port 18991
```

调用时使用 Authorization 请求头，值为 Bearer 加空格和本次生成的令牌。工作空间取 primary 或 32 位小写十六进制 ID，由服务端配置。旧版无 workspace 列时拒绝查询，不自动迁移。退出进程即可停用。

## 只读接口

- GET /api/v1/shops 返回当前空间的账号数组，每项含 id、label、status。包括绑定中的账号。
- GET /api/v1/shops/{shop_id}/coverage?day=2026-01-02 按北京时间业务日读取 detail_coverage，shop_id 使用列表返回的账号 id。示例响应如下。

```json
{"shop_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","day":"2026-01-02","sources":[{"kind":"daily","status":"partial","row_count":null,"updated_at":"2026-01-03T02:00:00+00:00"}]}
```

updated_at 保留采集端记录的带时区时间。row_count 是来源记录条数，不能当作成交订单数。空数组表示没有覆盖记录，不能推断采集完成、零成交或利润为零。接口不触发刷新，不返回原始消息或订单。

401 表示令牌无效，404 表示店铺不存在或不在本空间，409 表示尚未就绪，422 表示参数校验失败，503 表示数据库忙、不可用或表结构不兼容。遇到 503 应稍后重试，禁止触发全量采集作为补救。
