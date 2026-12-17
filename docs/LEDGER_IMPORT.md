# 官方报表导入与历史核查

适用于单店报表、售后主窗口和历史申请日回查。相关口径见[经营规则](BUSINESS_RULES.md)和[逐单支付核验](PAYMENT_EVIDENCE.md)。

## 写入边界

- 主账 `pdd.db` 和证据库 `collection.db` 必须位于同一个已核实的店铺目录。先校验登录身份、分页和报表范围。返回页或行显式声明的店号与当前店不符时整批拒绝。未提供店号时仍需原有会话核验。
- `ledger_import.transaction` 在建表完成后附加证据库，使用一次 `BEGIN IMMEDIATE` 提交两库的业务记录及覆盖。要求 SQLite 回滚日志模式，附加库使用 WAL 时停止导入。不得在事务中调用会隐式提交的 `executescript`。写入失败时两库均回滚，空表可能已创建。
- 售后主窗口和历史回查均先检查申请日、成功日、店号、编号和历史数据。拒绝单据本身发生的冲突，保留旧值和时点，同批其他合格单据仍可更新。字段缺失不能冲销明确退券，已成功的售后缺少原退券、券额变动、金额变化、件数变化、申请日或完成日变动均待核。申请范围包含今日时，今日不计入 `p_loaded` 完整日。单管理员快速更新只保存逐笔信息，不补整日覆盖，不解除既有冲突。
- 订单按北京时间归日。首尾两个不完整自然日仅参与逐单核对，不能新增整日覆盖。导出笔数有差异时，只有能按相同支付日和成交日逐单核对的完整日期才可补齐。支付金额使用买家实付与平台优惠，商家实收独立核对。跨日成交或未成团的支付保留待核，等待完整导出。
- 每个订单按商品号、SKU、规格、件数及金额核对历史行，允许行顺序变化。首次出现多商品订单时保留商品行，不把整单金额重复分配给各行。实收、支付凭据和覆盖只更新通过校验的部分。任何受影响日期均不得用同日的部分订单确认整日有效。相邻完整日可独立核验。正常复采每个完整日写一条 `p_loaded`，旧的区间记录仍可读，判断完整性须同时检查证据覆盖和未解除冲突。
- 待付款、待成交、已取消及未成交退款单不能同时带成交时间。遇到矛盾时整份文件在写入前停止，保留原有支付记录。旧库中成交日期与状态冲突的行不能证明成交。按支付日及成交日复核同笔订单，取得状态和成交时间相符的官方导出后再导入。待成交订单后续正常跨日成团可按原支付日核对。
- 为售后补历史 SKU 时，先对完整报表逐行核显式店号及北京时间成交日。日期须在导出页声明的起止日期内，仅选取当前窗口前且单号、规格、件数匹配的商品行。不匹配的文件不会登记摘要。旧库按店号和摘要将 `archive_lines` 与 `verified_files` 的 `archive_sku` 记录关联，复核日期越界或缺少来源的明细。
- 导入官方资金 ZIP 或实时资金记录时，逐日先对照 `source_days.n` 的历史核验笔数，再逐笔核对已有流水。旧明细丢行时，少于历史笔数的报表无法重新确认当天，也不会覆盖原核验时点或新增摘要。首次明确零笔仍可入账。实时资金的 `stamp` 保存保守的请求开始时点，`attempt` 记录写入尝试时点。

## 新增数据及恢复

首次正式导入在 `collection.db` 按需创建 `import_conflicts`。记录店号、来源、订单号、来源业务键、受影响的日期、原因、新旧对照、首次发现时间、最近尝试时间和解除时间。同一未解冲突重复出现只更新尝试时间。旧库无表时只读返回空集合，不自动重算历史。冲突记录保存在店铺库内，不向日志输出订单号或原始报表。

`source_days.status` 为 `partial` 时，旧行数和成功时点仅作为上次可信记录保留。相同来源的完整数据再次通过原值核对后才解除对应冲突。缺支付时间列的文件无法解除支付凭据变动。一项冲突消除后，同日如有其他冲突仍然待核。确有历史修订时，保留原始导出和修订依据，另行批准更正与重算范围，本次导入不自动接受冲突值。

## 历史库只读核查

在同一时点的单店备份副本上核实 `mid`。以下 SQL 在只读打开的 `pdd.db` 中执行，再将对应 `collection.db` 以只读方式附加为 `evidence`。使用参数绑定传入平台店号。运行前先检查表是否存在，老库缺表应列为证据缺失。只输出按日计数，分笔复核限授权人员。

```sql
-- 已成功售后双向核对，涵盖半笔账、金额及日期冲突。
WITH gaps(day) AS (
    SELECT p.day FROM p_ref p
    LEFT JOIN evidence.cases c ON c.mid=p.mid AND c.ref=p.ref
    WHERE p.mid=:mid AND p.status='退款成功'
      AND (p.day IS NULL OR c.status IS NOT '退款成功'
           OR c.sn IS NOT p.sn OR c.day IS NOT p.day OR c.amount IS NOT p.cents)
    UNION ALL
    SELECT c.day FROM evidence.cases c
    LEFT JOIN p_ref p ON c.mid=p.mid AND c.ref=p.ref
    WHERE c.mid=:mid AND c.status='退款成功'
      AND (p.status IS NOT '退款成功' OR c.opened IS NULL OR c.day<c.opened)
)
SELECT day,count(*) AS flags FROM gaps GROUP BY day;

-- 商品行、实收和独立支付凭据不一致时复核，不能用日合计相等替代。
WITH lines AS (
    SELECT mid,sn,day,count(*) n,min(received) received
    FROM evidence.parts WHERE mid=:mid AND day IS NOT NULL GROUP BY mid,sn,day
)
SELECT l.day,count(*) AS flags FROM lines l
LEFT JOIN p_sale s ON s.mid=l.mid AND s.sn=l.sn
LEFT JOIN evidence.payment_orders p ON p.mid=l.mid AND p.sn=l.sn
WHERE l.n<>1 OR s.day IS NOT l.day OR s.income IS NOT l.received
   OR (p.sn IS NOT NULL AND
       (substr(p.deal_at,1,10) IS NOT l.day OR p.income IS NOT l.received))
GROUP BY l.day;
```

1. 核查前暂停受影响店铺的并发同步，保存登记库、业务目录和调整记录。核对店号、备份清单和恢复校验结果，先恢复至独立目录。
2. 核对差异涉及的申请日、成交日、支付日、退款完成日及入账日。旧记录中已经丢失的退券或被覆盖的金额不能靠现存空值还原，需查旧备份并重新取得对应的官方凭据。新旧数字均须保留。
3. 在副本上验证重试不重复入账，未决日期不确认利润，正确恢复后再核对日表、订单明细、商品排行和导出。回退时恢复同一时点两库与配套代码，禁止只复制其中一个数据库。旧程序不识别新冲突表，回退前先核清未解冲突。
4. 离线回归从仓库根目录执行 `python -B -X utf8 -m unittest discover -s tests -p test_ledger_import.py`。使用合成数据及 SQLite 故障注入，未覆盖生产平台实际返回、主机断电和真实商家历史修订。
