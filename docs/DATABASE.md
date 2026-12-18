# 数据库设计

[架构](ARCHITECTURE.md) · [经营口径](BUSINESS_RULES.md) · [接口字段](API.md)

本文是 [开发基线 `0983200`](https://github.com/Mawenbo44/pdd-operations-dashboard/tree/09832002f5625d2e710561cbc945da3507f6f748) 的逻辑数据字典。实际建表和兼容逻辑分布在各 Python 模块中。部分表首次采集或确认写入后才创建。只读查询遇到缺表应说明来源尚未就绪。

## 数据归属

| 位置 | 内容 | 归属 |
| --- | --- | --- |
| `STATE_DIRECTORY/members.db` | `members`、`invitations` | 登录服务的成员身份、空间、角色和邀请 |
| `work/accounts/registry.db` | `accounts`、`automatic_labels`、`removed_accounts` | 全局店铺登记、自动命名标记及移除历史 |
| `work/accounts/{id}/pdd.db` | 原始明细、核算基础表、成本版本、今日快照 | 单店 |
| 同目录 `collection.db` | 来源覆盖、独立明细、账单、流量和推广证据 | 单店 |
| 同目录 `aftercare.db`、`jobs.db` | 人工复核和同步历史 | 单店 |
| 同目录 `incremental-v1.json`、`incremental-status.json`、`sync-status.json` | 增量结果、时间与运行状态 | 单店，可能尚未生成 |

`accounts.id` 为内部主键，`(workspace, label)` 唯一，`mall` 为绑定的平台店铺标识。单店库内 `mid` 或 `mall_id` 表示平台店铺。跨库关联在应用层完成。先用工作空间限定登记记录，再按登记 ID 选目录、按平台店铺标识过滤数据。单机脚本的默认数据路径不能代替多店路径。

## pdd.db

| 表 | 粒度与用途 |
| --- | --- |
| `detail_daily` | `(mall_id, state_date)`，平台日报 `payload` 和更新时间 |
| `detail_coverage`、`detail_runs` | 来源逐日的状态、行数与采集运行记录。覆盖键为 `(mall_id, kind, day)` |
| `detail_goods`、`detail_skus` | 商品和规格的当前记录，含库存、单买价与拼团价。商品含在售状态、近 30 天销量。主键没有快照日期 |
| `detail_orders`、`detail_promotion`、`promotion_day` | 订单明细、按日推广计划、推广日完整性标记 |
| `p_sale` | `(mid, line)` 成交行。`sn` 是订单号，`day`、`sku`、`qty`、`income` 为核算依据。同一订单可能有多行 |
| `p_ref`、`p_return` | 退款按 `(mid, ref)` 区分，退回件数另按关联行和日期记录 |
| `p_loaded`、`p_check`、`p_fee` | 导入区间及行数、逐日核验记录、指定日期的平台费用 |
| `p_cost`、`p_cost_detail` | 共同使用 `(mid, sku, since)`。基础单价与分项成本按生效日匹配 |
| `p_cost_order`、`p_cost_log` | 按 `(mid, sn)` 保存单笔核算依据，变更日志记录序号、时间、变化、影响和撤销关系 |
| `today_snapshot`、`quick_order` | 增量快照及订单辅助信息，正式报表到达后重新核验 |

重点源码为 `work/detail_store.py`、`work/profit_store.py`、`work/cost_book.py` 和 `work/quick_sync.py`。原始明细中 `*_yuan` 以元表示，不能和核算表中的整数分直接相加。原始 JSON 需要按字段转换。

## collection.db

| 表 | 业务键和读取规则 |
| --- | --- |
| `source_state`、`source_days` | 前者按 `(mid, source)` 保存最近状态，后者按 `(mid, source, day)` 保存 `status`、行数 `n`、成功时点 `stamp` 和尝试时点 `attempt` |
| `parts` | `(mid, sn, line)`。商品 `gid`、SKU、件数、商品总价 `total`、买家实付 `paid`、平台优惠 `platform`、订单实收 `received` |
| `cases`、`changes` | 售后按 `(mid, ref)`，订单变化按 `(mid, sn, checked)`。发现变化的时间未必是平台操作时间 |
| `archive_lines`、`trade_display`、`order_recheck` | 历史订单行、日报展示证据与订单回查结果，辅助补核 |
| `bills` | `(mid, bid)` 分笔流水，含 `day`、`sn`、带方向金额 `amount`、分类及原始信息。按店铺与订单、日期建索引 |
| `traffic`、`product_checks` | 按店铺、商品和日期核对 UV、PV 与支付件数，另存商品采集状态 |
| `ad_flow`、`promotion_report`、`ad_performance` | 推广账户流水、分天报表、归因成交与净成交等效果数据 |
| `verified_files`、`campaign_lines`、`campaign_days` | 报表区间及摘要、推广计划行和逐日覆盖 |
| `fund_view`、`fund_limits`、`fund_limit_checks`、`deposit_rows` | 余额快照、限制明细、限制检查和保证金记录。余额取对应时点，不能跨日累加 |

查询入口见 `work/business_ledger.py`、`work/order_evidence.py`、`work/merchant_exports.py`、`work/traffic.py` 和 `work/fund_view.py`。一个订单可能关联多条商品行、多个售后和多笔入账。先分别汇总到同一粒度再连接，避免多对多连接放大金额。`p_sale.line` 与 `parts.line` 属于不同来源，不能只凭行号相等判定为同一行。

## 手工核实与任务轨迹

- `aftercare.db` 中 `review` 和 `service_review` 分别记录售后调整和待识别费用用途。按店铺及对应业务编号读取最新修订，保留撤销记录。费用复核同时校验原始账单是否变化。
- `jobs.db` 中 `job_log` 保留任务和步骤的起止时间、模式与结果。同步状态文件服务于即时展示，历史排查使用执行记录结合逐日覆盖。

## 示例查询

以下查询用于授权的只读副本。`:mid`、`:start`、`:end`、`:sku` 和 `:day` 为绑定参数。区间含首尾两日。

在 `collection.db` 中检查已登记的覆盖与失败记录。应把结果与预期日期和来源清单比较，缺行本身也是缺口。

```sql
SELECT source, day, status, n, stamp, attempt
FROM source_days
WHERE mid = :mid AND day BETWEEN :start AND :end
ORDER BY day, source;
```

在 `pdd.db` 中查某天适用的基础单价。正式核算还要应用订单覆盖和分项规则。

```sql
SELECT sku, since, cents
FROM p_cost
WHERE mid = :mid AND sku = :sku AND since <= :day
ORDER BY since DESC
LIMIT 1;
```

## 写入、升级与恢复

1. 以店铺、来源和完整区间为提交边界。`save_bills` 在事务中检查流水编号、日期、订单号和金额，旧流水缺失或冲突时拒绝该批次。失败标记可能和上次成功行数并存，读取时先看状态。
2. 结构升级须兼容旧库。用临时新库和旧版副本验证重复执行、失败回退、行数、关键金额及唯一约束。分库读取要核对采集时点，禁止假定多个 SQLite 文件天然共享一个事务。
3. `work/shop_backup.py` 备份登记库和处于 `ready` 状态店铺的指定数据文件，使用 SQLite 备份接口、完整性检查、文件摘要及临时恢复校验。成员库和浏览器授权环境需另做恢复安排。
4. 恢复先放入新目录，核对清单、店铺对应关系、时间点、近几日对账结果和人工修订。核对通过后再按发布计划切换。保留原目录与回退路径。

## 经营档案

每店 `decisions.db` 的 `journal(mid,rev,kind,data)` 用平台店铺号与递增版本作联合主键。首次有效写入才建库，使用 SQLite 事务校验版本。更正同日同来源同 SKU 同类型样本时追加新版本，撤回后不恢复旧值。行动基线和保护条件在创建时固定，结束时保存复盘快照。整店备份包含此库，老备份可缺省。程序回退保留此文件。公开月报缓存在 `work/accounts/sugar-casde.json`，独立于整店备份，校验后原子替换。

## 规划边界

当前商品和 SKU 记录不足以还原每天的库存、在售状态和价格。后续需按店铺、商品、SKU 与采集时点追加快照。经营建议及复盘另存规则版本、窗口、证据引用和执行记录，避免写回原始流水。详见[路线图](ROADMAP.md)。

## 授权行情与跨期证据

每店 collection.db 增加 `peer_daily`、`opportunity_prices` 和 `refund_rechecks`。采集时建表，旧库只读返回缺失。前两者按店铺及自然日隔离，存聚合指标或机会商品快照。后者按商家和订单记录上次核查时间、状态，不能代替整日覆盖。原始订单与售后键不进入模型。详见[同行采集](PEERS.md)和[跨期售后](REFUND_BACKFILL.md)。

## 支付凭据和结算核对

单店的 `collection.db` 在首次接收合格支付报表时增加 `payment_orders` 与 `payment_days`。见[支付与成交分流核验](PAYMENT_EVIDENCE.md)。只读旧库不触发迁移。支付日汇总与成交日入账分别核实，报表未覆盖整日、跨日分流不完整或金额发生冲突时保留待核。待结算复核按订单号关联已核资金和售后，历史无覆盖的日期不能据此视作已结清。

## 商品运营数据

- 每店 `collection.db.supply_snapshot(mid,day,term,checked,items)` 按店铺、北京采集日唯一。items 仅含允许的来源、商品、供应商、展示规格、价格、起订量、整款已售及下限标志。商品链接只保留 gid。仅接受有效非空结果，拒绝较旧的同日快照。超过 7 天或采集失败显示状态，保留最后有效结果。
- 每店 `operations.db` 在写入时创建。`items(mid,kind,id,data)` 保存草稿、任务、测款、反馈、有效及归档报价和预算配置。`journal(mid,nonce,signature,checked,role,op,ref,state)` 记录请求摘要与状态，(mid,nonce) 唯一。按店锁和即时事务校验审批、冻结预算。提交前单独持久化待核和请求指纹，网络超时不会自动重发。
- 店铺备份包含运营库并校验归属。恢复到空目录后，遇到可能在备份时间之后已发出的上架申请，必须先查官方后台或停用正式提交，再核对回执。平台令牌、原图、模型密钥均不随店铺库备份。

## 分规格验证与报价样本

单店 `collection.db` 在对应采集任务中按需建表。只读端兼容无表旧库。以下样本不写入交易或资金表。

- `review_mix(mid,day,checked,report)` 以平台店铺号和北京时间采集日为键。报告含来源覆盖、成交日、初评日、商品、规格与计数。关联订单号仅在内存中使用。同日重复采集须检查时点和样本完整性。保留最近 90 个自然日的快照，读取时不跨快照累加评价。
- `retail_days` 以平台店铺号和自然日为键。先占用当日请求再保存白名单字段。授权范围摘要和有效期控制展示，关闭后不可读。详见 [零售检索及保留策略](RETAIL.md)。
- 批发历史从原有 `supply_snapshot` 按近 90 天读取。机会商品标题无法保证身份稳定，仅作当日线索。上线前没有采集过的报价不回填。恢复旧程序时保留新增旁表，旧版本可忽略。

单店 `collection.db` 的 `buyer_quotes(mid,day,goods,checked,report)` 保存核验过的买家端规格选项。主键为店铺、北京时间观察日和外部商品编号。完全相同的重试幂等，冲突拒绝写入，禁止覆盖首份观察。只读最近 90 个自然日，下一次写入时清理更早样本。今日没有复核时只能查历史。

## 智能上新与实物素材

- 在各店 `operations.db` 中，`launch_runs(mid,id,data)` 按方案保存输入、演练标记、证据、方案、确认的规格及草稿引用。修改需求另外生成方案。操作流水沿用 `journal`，草稿与审批沿用 `items`。金额仍为整数分。没有写入历史 SKU 进货成本或利润账本。
- `launch_upload(mid,digest,ref,checked,url)` 以店铺号与图片摘要为键，首次向平台发请求前先提交占位。成功后复用已确认链接。空链接表示回执待核，不自动重传。
- 单店 `collection.db` 新增 `launch_media(mid,gid,title,checked,url,digest,photo)`。从已核本店目录优先选取近期有销售记录的商品，最多 8 张，每张不大于 3 MiB。全部失效时保留旧快照，单张失败保留对应旧图与原采集时刻。读请求不建表。
- 回退时停止新发布和上传，保留现有表与不确定回执，恢复上一版程序。不得通过删除发品防重记录、批量回写历史数据或还原过时的真实账本来撤销演练。

## 增量窗口与商品快照

- 增量缓存中的 `since` 继续用作采集游标。组装报表只枚举含今天的近 90 个自然日，窗口外的订单和退款凭据仍可参与跨期匹配。查询不改写缓存。
- 商品流量以店铺、商品和业务日为键，访客与浏览必须同时可用且访客不超过浏览。缺字段回包不得拼入原完整快照。已存的矛盾记录在读取时不计有效证据。`product_checks` 中 `complete` 表示整窗齐全，`latest` 表示最新应披露日齐全但部分历史日缺值，`partial` 表示最近日仍有缺口。最新日缺失时来源保持 `waiting`，后续复查只重试尚未核实的商品。
- 图片上传只在确定没有发出平台上传请求时释放这一次的空占位。可能已经提交的请求仍保持待核，禁止盲目重传。没有新增数据表或历史账目迁移。

### 资金编号和商品支付证据

- `collection.db.bills` 继续按店铺与原始编号索引。导出本地编号与实时编号互验时，先保留已有对应，再逐项匹配同店、入账秒、日期、订单号、有符号金额、类型、明细及描述。导出日须整日一一匹配。原主键、人工核对和导出证据保留，平台编号写入 `meta.platformBillId`。冲突、歧义或缺行时回滚。
- `product_payment` 由商品流量采集初始化，主键为 `mid,day,gid`，保存金额分值与原始元值、支付单数和件数、成功时间与最近尝试状态。缺字段或重新采集失败保留旧值并标记过期。读取不建表，旧库缺表时不输出商品定位。只读证据不改变利润。回退程序时可保留此表和元数据。

## 退款和实收复采的事务边界

售后整窗、历史申请日回查和单行订单正式导入使用同一店铺目录的文件库。主连接打开 `pdd.db`，附加 `collection.db`，两库均要求使用 SQLite 回滚日志。按完整窗口或单个历史申请日提交。初始化表结构可以单独完成，业务明细、来源快照及覆盖标记在同一事务内生效。多商品行仍只保存商品凭据，暂停覆盖正式实收。独立跨期单笔核查不证明整日覆盖。

`collection.db.snapshot_conflicts` 是新增的冲突日志。按店铺 `mid`、来源 `source`、业务键 `item`、订单 `sn` 和受影响日期 `day` 查询。订单以订单号为键，售后以售后编号为键。字段 `field` 标识差异类型，`prior` 和 `incoming` 保存 JSON 值，金额单位为分。退款申请日、原结案日和新结案日可能不同，同一冲突可以对应多行，不能将这些行汇总为退款。检测时间为 `detected`，复核通过后填写 `resolved`。查询旧库时没有此表视为没有新增日志，不在只读路径建表。

拒绝批次时回滚业务写入，单独保留冲突和受影响的覆盖状态。用以下只读查询按店铺定位待核日期。

```sql
SELECT source, day, field, count(DISTINCT item) AS affected
FROM snapshot_conflicts
WHERE mid = :mid AND resolved IS NULL
GROUP BY source, day, field
ORDER BY day, source;
```

升级前先暂停该店写入，成对备份并在副本验证两库。旧版可能已产生主账有成功退款而售后库缺行的记录。可将凭据库以只读方式附加为 `evidence`，对主账执行下列检查。仅凭差异不能判定哪一侧正确，须核对原始报表和资金流水。

```sql
SELECT p.day, count(*) AS affected
FROM p_ref p LEFT JOIN evidence.cases c ON c.mid=p.mid AND c.ref=p.ref
WHERE p.mid=:mid AND p.status='退款成功'
  AND (c.ref IS NULL OR c.sn IS NOT p.sn OR c.day IS NOT p.day
       OR c.amount IS NOT p.cents OR c.status IS NOT p.status)
GROUP BY p.day;
```

保留历史备份和原始导出，按申请日补取售后、按成交日补取订单，再逐笔核对结案日和资金入账日。缺失的旧退券金额无法从空值推断。回退时应同时恢复同一备份时点的两库，旧版程序不能完整识别新冲突日志。
