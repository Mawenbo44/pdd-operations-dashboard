# 数据库设计

[架构](ARCHITECTURE.md) · [经营口径](BUSINESS_RULES.md) · [接口字段](API.md)

本文是 [开发基线 `0983200`](https://github.com/Mawenbo44/pdd-operations-dashboard/tree/09832002f5625d2e710561cbc945da3507f6f748) 的逻辑数据字典。实际建表和兼容逻辑分布在各 Python 模块中。部分表首次采集或确认写入后才创建。只读查询遇到缺表应说明来源尚未就绪。

## 数据归属

| 位置 | 内容 | 归属 |
| --- | --- | --- |
| `STATE_DIRECTORY/members.db` | `members`、`invitations` | 登录服务的成员身份、空间、角色和邀请 |
| `work/accounts/registry.db` | `accounts`、`automatic_labels`、`removed_accounts`、`return_cost_rules` | 店铺登记、自动命名标记、移除历史和分工作空间的售后规则 |
| `work/accounts/assistant-access.db` | `grants`、`attempts` | 按工作空间隔离的模型服务商授权与每月请求用量 |
| `work/accounts/{id}/pdd.db` | 原始明细、核算基础表、成本版本、今日快照 | 单店 |
| 同目录 `collection.db` | 来源覆盖、独立明细、账单、流量和推广证据 | 单店 |
| 同目录 `aftercare.db`、`jobs.db` | 人工复核和同步历史 | 单店 |
| 同目录 `incremental-v1.json`、`incremental-status.json`、`sync-status.json` | 增量结果、时间与运行状态 | 单店，可能尚未生成 |

`accounts.id` 为内部主键，`(workspace, label)` 唯一，`mall` 为绑定的平台店铺标识。单店库内 `mid` 或 `mall_id` 表示平台店铺。跨库关联在应用层完成。先用工作空间限定登记记录，再按登记 ID 选目录、按平台店铺标识过滤数据。单机脚本的默认数据路径不能代替多店路径。

## 外部模型授权

仅在店主保存设置时创建授权库，普通查询不会建库。缺失或不可读时仅本地分析。授权库不参与单店报表指纹或店铺账本恢复。迁移时保护其文件权限，不能以还原某家店的方式恢复旧授权或减少本月已用量。

- `grants` 以 `(workspace, revision)` 追加服务商选项、请求上限与生效时间。停用也追加版本。申请变更必须匹配当前版本。
- `attempts` 记录空间、北京时间月份和时间、授权版本、角色、服务商与模型。没有问题、答案、密钥、店铺报表或用户标识。现有网关只提供角色和空间，无法凭这张表追溯到具体成员。
- 对外请求先在同一写事务中核对版本和剩余额度，再记录尝试。失败、追加查询与切换备用服务商均占用次数。月内停用再开不重置。次数不代表计费金额。

## 成员会话撤销

登录服务在事务中为旧成员表增加 `session_epoch INTEGER NOT NULL DEFAULT 0` 和 `revoke_member_sessions` 触发器。账号启停、身份字段及凭据变更会递增会话版本。独立店主变更时同时递增原团队的版本，重新启用不会恢复旧令牌。独立 API 不建表，不写库，兼容缺少该列的旧库。旧库未升级前无法检测两次请求间的停用再启用。升级范围不涉及经营账。

## pdd.db

| 表 | 粒度与用途 |
| --- | --- |
| `detail_daily` | `(mall_id, state_date)`，平台日报 `payload` 和更新时间 |
| `detail_coverage`、`detail_runs` | 来源逐日的状态、行数与采集运行记录。覆盖键为 `(mall_id, kind, day)` |
| `detail_goods`、`detail_skus` | 商品和规格的当前记录，含库存、单买价与拼团价。商品含在售状态、近 30 天销量。主键没有快照日期 |
| `detail_orders`、`detail_promotion`、`promotion_day` | 订单明细、按日推广计划、推广日完整性标记 |
| `p_sale` | `(mid, line)` 成交行。`sn` 是订单号，`day`、`sku`、`qty`、`income` 为核算依据。同一订单可能有多行 |
| `p_sale_bundle` | `(mid, sn)` 已核多规格订单。首次合格导入时创建，`body` 保存白名单商品行、两类时点、履约、金额和采用的报表格式，`digest` 为规范 JSON 的 SHA-256。读接口不建表 |
| `p_ref`、`p_return` | 退款按 `(mid, ref)` 区分，退回件数另按关联行和日期记录 |
| `p_loaded`、`p_check`、`p_fee` | 导入区间及行数、逐日核验记录、指定日期的平台费用 |
| `p_fee_log` | 首次人工改费时创建。按 `(mid, day, revision)` 取最新修订。追加保存 `old_cents`、`new_cents`、`actor`、`memo`、北京时间 `stamp` 和撤销引用 `undo_of`。金额为空代表没有手工覆盖。日志与 `p_fee` 在同一事务提交 |
| `p_cost`、`p_cost_detail` | 共同使用 `(mid, sku, since)`。基础单价与分项成本按生效日匹配 |
| `p_cost_order`、`p_cost_log` | 按 `(mid, sn)` 保存单笔核算依据，变更日志记录序号、时间、变化、影响和撤销关系 |
| `p_cost_policy` | `(mid,kind,subject,since)` 记录本店特殊计费规则。`bundleFees` 用 `shop` 和生效日期保存按单费用方式，`supplementLink` 用商品 ID 和 `all` 保存面额分数。仅在成本提交事务内建表，日志与撤销共用 `p_cost_log`。旧库无表时按原规则读取 |
| `today_snapshot`、`quick_order` | 增量快照及订单辅助信息，正式报表到达后重新核验 |

重点源码为 `work/detail_store.py`、`work/profit_store.py`、`work/cost_book.py` 和 `work/quick_sync.py`。原始明细中 `*_yuan` 以元表示，不能和核算表中的整数分直接相加。原始 JSON 需要按字段转换。

新多规格订单的 `p_sale` 只记一行，`line=sn`，`goods_id`、`sku` 留空，件数为全部原行之和。空 SKU 本身不授予整单成本权限。读取时校验摘要、主账、原始行和支付凭据。旧库没有组成表时，历史多行仍需由正式报表重新验证。重放原文件前先核实覆盖及差异，禁止直接用 SQL 合并成交行。

`incremental-v1.json` 可选 `orderItems` 按订单号保留增量返回的组合商品行，每行只存商品 ID、SKU、规格与件数。仅用来与正式报表对照，不能单独产生实收。整单成本覆盖的 `composition` 摘要绑定同店订单、成交日、实收及排序后的每个商品、规格和件数。回退时还原同一备份中的两库及增量快照，旧代码无法识别组合订单。

## collection.db

| 表 | 业务键和读取规则 |
| --- | --- |
| `source_state`、`source_days` | 前者按 `(mid, source)` 保存最近状态，后者按 `(mid, source, day)` 保存 `status`、行数 `n`、成功时点 `stamp` 和尝试时点 `attempt` |
| `parts` | `(mid, sn, line)`。商品 `gid`、SKU、件数、商品总价 `total`、买家实付 `paid`、平台优惠 `platform`、订单实收 `received` |
| `import_conflicts` | 导入时创建。保存单据冲突前后值、来源、受影响日和发现、尝试、解除时间。未解除的日期不能确认，详见[导入与历史核查](LEDGER_IMPORT.md) |
| `cases`、`changes` | 售后按 `(mid, ref)`，订单变化按 `(mid, sn, checked)`。付款日重导发现范围外的成交单正常发货或签收时，`changes.checked` 记新观察时间，平台事件时间保存在 `payment_orders.shipped/received`，已核明细的 `checked` 仍属原成交日批次 |
| `archive_lines`、`trade_display`、`order_recheck` | 历史订单行、日报展示证据与订单回查结果，辅助补核 |
| `refund_shipments` | 店号、订单号和原复查时间唯一。仅在新订单文件确认收货、旧商品行与付款记录同批且与发货中复查相符时，在替换前保存旧批次、复查、履约时点及金额分项。若沿用原成交批次，须另有与 `replaced` 同时的发货到收货状态变化。与整份导入一并提交或回退，不作为新增收入或结账记录 |
| `order_recheck_history` | 店号、订单号和替换时间唯一。复查状态或实收变化时，和最新记录在同一事务中保留上次时间、状态、实收分。相同复查不增加历史。只读旧库缺表时不推断发货中状态，采集自动建表 |
| `bills` | `(mid, bid)` 分笔流水，含 `day`、`sn`、带方向金额 `amount`、分类及原始信息。按店铺与订单、日期建索引 |
| `traffic`、`product_checks` | 按店铺、商品和日期核对 UV、PV 与支付件数，另存商品采集状态 |
| `ad_flow`、`promotion_report`、`ad_performance` | 推广账户流水、分天报表、归因成交与净成交等效果数据 |
| `verified_files`、`campaign_lines`、`campaign_days` | 报表区间及摘要、推广计划行和逐日覆盖 |
| `fund_view`、`fund_limits`、`fund_limit_checks`、`deposit_rows` | 余额快照、限制明细、限制检查和保证金记录。余额取对应时点，不能跨日累加 |

查询入口见 `work/business_ledger.py`、`work/order_evidence.py`、`work/merchant_exports.py`、`work/traffic.py` 和 `work/fund_view.py`。一个订单可能关联多条商品行、多个售后和多笔入账。先分别汇总到同一粒度再连接，避免多对多连接放大金额。`p_sale.line` 与 `parts.line` 属于不同来源，不能只凭行号相等判定为同一行。

未结售后复采沿用原退券金额时，`cases.coupon` 和 `profit_source` 中的 `returnCouponAmount` 保持一致，`cases.checked` 保留原凭据时间。退款成功日仍取本次结案日。已记录的退券金额冲突须由完整报表明确核实，单笔回查不能解除。无需表结构迁移。历史已丢失的金额需对照原始导出，按申请日补采并核对结案日及扣账日，不能将空值当作零回填。

### 窗口以前的回款原单

`collection.db.archive_receipts` 按 `(mid,sn)` 唯一保存用于核实本期回款的历史订单。`day` 为原成交日，`paid`、`platform`、`received` 为非负整数分且前两项合计为正的实收。`status`、`checked`、`digest` 分别保存原单状态、核验时点和源报表 SHA-256。仅在导入流程建表。读取时须在同店 `verified_files` 中找到 `kind='archive_receipts'` 且覆盖该成交日的摘要。旧库无表或依据不完整时不授予核验状态。

`collection.db.archive_fulfilment` 只保存命中的期前单行订单。按 `(mid,sn)` 唯一保存原成交日、买家实付、平台优惠、商家实收、状态、成交/发货/确认收货时点、核验时点及源文件摘要。时间统一为北京时间，缺失事件留空。读取须同时有同店同单同日的有效规格和 `archive_fulfilment` 文件来源，不能替代 `archive_receipts`、支付凭据或新增销售。旧库只读时不建表，首次补采时增建。重复导入验证内容，发生冲突时整次回滚。

仅在本期闭日账单已有对应订单覆盖时选择历史原单。订单存在于可比的边界商品行、付款凭据与销售账本时，优先核对这三者。原始历史文件与已留存信息冲突时禁止覆盖。重导同一文件保持幂等。该表不授予整日销售覆盖，也不向 `parts`、`payment_orders`、`p_sale` 或成本表补入销售。备份与回退按整店两库同一时点处理。旧版可忽略新增表，回退后需重核跨期状态。

补采沿用 `source_state` 的 `refund_days` 和 `trade_days` 来源键，分别记录最近一次售后申请日补采和历史日报补采的执行状态。实际覆盖仍核对 `source_days`、`cases`、`p_loaded`、`p_ref`、`detail_coverage` 和原始行。存在主账售后但缺 `cases` 时按同店 `profit_source` 的原申请时间恢复日期，缺失或异单的响应不能覆盖原记录。复算和检查计数只存在当前读取的内存中，不新增财务表，不回写历史成本和利润。

以下 `source_days` 行只描述后续工作，采用当前店铺和业务日期作为范围。行数与核实时间留空，只记尝试时间，不能作为完整覆盖或财务依据。

| source | 保存内容与用途 |
| --- | --- |
| `refund_retry` | 冲突申请日上次尝试时间，优先补查从未尝试的日期 |
| `trade_retry` | 交易日报未返回日期为 `missing`，返回后仍未核实为 `incomplete` |
| `ad_spend_recheck` | 附带邻日花费与已采值不同，等待该日作为目标再次读取。正式修订与冲突仍由 `promotion_revisions` 和 `ad_spend_conflict` 记录 |

## 手工核实与任务轨迹

- `registry.db` 中的 `return_cost_rules(revision, workspace, enabled, stamp, zero_reships)` 只追加。按已就绪的登记目录、平台店铺号和所属工作空间读取最新版本。`enabled` 表示未另记的退货回收及账外支出归零，`zero_reships` 表示未另记的已完成补寄归零，均默认关闭。读旧库不建表，旧版只有退货规则时补寄仍关闭。获得店主明确指示后由 `return_rules.configure` 在写事务内验证工作空间及上一版本，按需扩列并追加新版本。原值不变则幂等。回退时按当前版本追加旧设置，不删除历史记录。该表随登记库备份，登记库和售后库及其 WAL 的变化均使工作台缓存失效。
- 一次性补差价成本与普通实物单价分开保存。`p_cost` 基础单价为零，`p_cost_detail` 保存 `charge`，一次性版本另存 `anchor` 和总分数 `total`。同一事务只在首笔 `p_cost_order` 登记一次实际总成本，版本与整单覆盖共享一条 `p_cost_log` 并一起撤销。旧版读取基础单价和整单覆盖也只会扣一次。缺少匹配的首笔凭据时禁止把后续订单按免费处理。

- `aftercare.db` 中 `review` 和 `service_review` 分别记录售后调整和待识别费用用途。按店铺及对应业务编号读取最新修订，保留撤销记录。两项复核都校验原始凭据签名和人工版本。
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
3. `work/shop_backup.py` 备份登记库及已绑定店铺的指定文件，包括已有平台店号但重登失败的 `retry` 店铺。首次扫码未绑定的空记录只保存登记信息。绑定进行中、缺少应备账簿、主账身份不唯一或与登记不符时，不发布本轮备份。使用 SQLite 备份接口、完整性检查、文件摘要及[临时恢复校验](SYNC_RECOVERY.md)。成员库和浏览器授权环境需另做恢复安排。
4. 恢复先放入新目录，核对清单、店铺对应关系、时间点、近几日对账结果和人工修订。核对通过后再按发布计划切换。保留原目录与回退路径。

## 经营档案

每店 `decisions.db` 的 `journal(mid,rev,kind,data)` 用平台店铺号与递增版本作联合主键。首次有效写入才建库，使用 SQLite 事务校验版本。更正同日同来源同 SKU 同类型样本时追加新版本，撤回后不恢复旧值。行动基线和保护条件在创建时固定，结束时保存复盘快照。整店备份包含此库，老备份可缺省。程序回退保留此文件。公开月报缓存在 `work/accounts/sugar-casde.json`，独立于整店备份，校验后原子替换。

## 规划边界

当前商品和 SKU 记录不足以还原每天的库存、在售状态和价格。后续需按店铺、商品、SKU 与采集时点追加快照。经营建议及复盘另存规则版本、窗口、证据引用和执行记录，避免写回原始流水。详见[路线图](ROADMAP.md)。

## 授权行情与跨期证据

每店 collection.db 增加 `peer_daily`、`opportunity_prices` 和 `refund_rechecks`。采集时建表，旧库只读返回缺失。前两者按店铺及自然日隔离，存聚合指标或机会商品快照。后者按商家和订单记录上次核查时间、状态，已结扣账和窗口外未结申请共用，每单每天至多一次，不能代替整日覆盖。原始订单与售后键不进入模型。详见[同行采集](PEERS.md)和[跨期售后](REFUND_BACKFILL.md)。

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
- 商品流量以店铺、商品和业务日为键，访客与浏览必须同时可用且访客不超过浏览。缺字段回包不得拼入原完整快照。已存的矛盾记录在读取时不计有效证据。`product_checks` 中 `complete` 表示整窗齐全，`latest` 表示最新应披露日齐全但部分历史日缺值，`partial` 表示最近日仍有缺口。`blank` 仅表示报表覆盖连续 30 天、曾经有效且末两天六个字段明确为空。该标记不能独立证明商品下架、零访客或零支付。任务和页面须按同店同日商品清单、交易与流量依据重新判断。仅符合下架且未披露全部条件时停止当天重复请求。其他缺项继续 `waiting`，仅重试未核实的商品。
- 商品流量的 `source_state` 按已核实的实物商品目录判定。用 `p_sale` 和 `parts` 核对专用补差价链接，保留其已采的 `traffic`、`product_checks` 和 `product_payment` 原始记录。链接改卖实物或原单核验失效时不再排除。
- 图片上传只在确定没有发出平台上传请求时释放这一次的空占位。可能已经提交的请求仍保持待核，禁止盲目重传。没有新增数据表或历史账目迁移。

### 资金编号和商品支付证据

- `collection.db.bills` 继续按店铺与原始编号索引。导出本地编号与实时编号互验时，先保留已有对应，再逐项匹配同店、入账秒、日期、订单号、有符号金额、类型、明细及描述。导出日须整日一一匹配。原主键、人工核对和导出证据保留，平台编号写入 `meta.platformBillId`。冲突、歧义或缺行时回滚。
- `product_payment` 由商品流量采集初始化，主键为 `mid,day,gid`，保存金额分值与原始元值、支付单数和件数、成功时间与最近尝试状态。缺字段或重新采集失败保留旧值并标记过期。读取不建表，旧库缺表时不输出商品定位。只读证据不改变利润。回退程序时可保留此表和元数据。

## 单店登记、读取与恢复

- 首次绑定先验证已持久化快照中的平台店号，持有店铺操作锁建立主账与采集库的必要表，再确认登记。首次同步未启动时，可备份已核实的新店，覆盖表保持空白。已登记的店铺重登前检查原有两库。缺库、错店、软链接等异常均暂停，不能创建空账本代替历史数据。
- 单店服务按登记 ID、就绪状态、实际目录及平台店号核对。利润和今日页从只读连接查询。生成报表前检查带店号的表，读取旧 HTML 时仅提取并复核其中的单店数据，用当前模板展示。店号冲突时先在隔离副本中核对目录与注册表，再从可用备份恢复或重新生成，禁止直接修改历史记录里的店号。
- 网关及单店进程启动时，仅在能取得店铺操作锁后处理遗留忙碌状态。保留步骤，进行中的任务记为中断，并原子写回结束时间及递增版本。存在活跃持锁者时跳过。磁盘写入失败需先检查目录权限和空间，恢复后重启复核或重新同步。
- 创建和恢复备份时核对清单摘要、SQLite 完整性、注册表与主账身份，检查采集、成本、资金、运营、售后、决策及其他带店号字段的记录，也核对增量文件店号。保留早期采集器在目录快照等旧表中使用的未识别标记，不能用其证明店铺归属。发现异店数据时拒绝发布备份，不轮换上一份已验证快照。先在全新私有目录恢复验证，再核实店号和各库业务日期。
- 既有服务器需单独升级独立发布器，才能使用新增的维护锁、停机失败退避和启动恢复保护。细节见[自动发布](AUTO_DEPLOY.md)。本次应用更新不会重算历史、重建丢失的旧账或自动补采。

### 订单优惠凭据

单店 `collection.db` 由采集写入端按需建表，读报表不建表。店铺号 `mid` 必须与登记、登录态、主账一致。金额按整数分保存，`checked` 为带时区的观察时间。旧程序回退可保留新增表，恢复历史数据需使用同一时点的整店快照。

| 表或来源 | 业务键 | 写入与核验 |
| --- | --- | --- |
| `payment_terms` | `mid, sn` | 邮费 `freight` 和店铺优惠 `discount`。重导的空值不能覆盖已知金额，更改已知金额走订单冲突处理。与商品行、销售和支付凭据在同一导入事务提交。 |
| `source_days` 的 `payments` | `mid, source, day` | 同一导出中完整支付日的去重笔数和时间，与 `payment_days` 交叉核验。历史库缺此标记时仍检查原始支付日覆盖。 |
| `order_discounts` | `mid, sn` | `day` 对应成交日，未成团退款用支付日。`total` 为商品总价，`received` 为核对用的买家实付加平台优惠，未成团时不入成交账。`marketing, multi, threshold` 分别为商家营销优惠、满件折扣、满减。保存前在写事务内重新读取同一订单并逐项核验，不保存网页。旧值不一致时保留原记录。 |
| `discount_attempts` | `mid, sn` | `retry` 为下次可查时间。成功写入订单优惠时同事务清除。重试时间不能证明订单已核实。 |
| `discount_source_gaps` | `mid, sn` | 采集事务记录未识别来源的安全类型、支付日期、业务日期、商品总额、邮费、净额、词表版本与复试时点。成功写入凭据时同事务清除。旧库无表时仅读其他证据，不能代替任何金额 |
| `promotion_revisions` | `mid, day, prior_digest, digest, decision` | 同日新旧花费及文件摘要，`decision` 记录 `disputed` 或 `accepted`。争议日另记 `source_days.ad_spend_conflict`，保留原数并暂停引用两个版本，待官方分天与已结推广账户同额后解除。 |
| `promotion_components` | `mid, day, digest` | 通过验证的分天报表按摘要保存 `total, spend, coupon`。核验总营销花费等于推广加结算券，读取时还须匹配同店已验证文件、日期和当前有效推广金额。旧格式缺拆分时不推算。 |
