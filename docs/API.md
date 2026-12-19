# 工作台接口与独立只读 API

[架构](ARCHITECTURE.md) · [数据字典](DATABASE.md) · [业务口径](BUSINESS_RULES.md)

浏览器工作台沿用[业务基线 `0983200`](https://github.com/Mawenbo44/pdd-operations-dashboard/tree/09832002f5625d2e710561cbc945da3507f6f748) 的同源接口，以 `work/native_web.py`、`work/merchant_console.py`、`deploy/login/auth.py` 为准。下列工作台约定不适用于文末的[只读 API 试点](#只读-api-试点)。两者分别运行，当前没有对外开放的第三方 API。

## 通用约定

- 使用站点同源路径。登录、加入与团队管理按页面表单提交，其余业务写入采用 JSON 并传 `X-Dashboard: sync`，由服务端检查来源和权限。客户端不提交工作空间或角色作为授权依据。
- `{id}` 是 `/accounts/data` 返回的 32 位小写十六进制登记 ID。`mall` 是平台店铺标识。订单号、SKU 和商品 ID 应按标识符处理，避免数值转换丢失精度。
- 日期使用北京时间 `YYYY-MM-DD`。工作台汇总和带 `¥` 表头的金额按整数分读取，成本表单使用元的十进制字符串。原始报表、比例和状态看具体字段定义。`null` 表示值不可用，不能统一替换为 `0`。
- `owner` 能管理本空间店铺、成员、成本和人工核算。`operator` 可以读取报表与发起同步。`viewer` 可以读取报表。成员能看到所在空间内所有店铺，含页面提供的当前报表导出。整店打包及成本管理接口限店主。

## 工作台认证与请求限制

- 网关仅接受受信代理提供的成员身份。调度、绑定和单店进程分别校验独立凭据，不接受无身份的本机业务请求。具体见[主机配套升级](SECURITY_UPGRADE.md)。
- Web 会话有效期 12 小时。最多 4096 个会话，同一账号最多 32 个，新增登录优先淘汰本账号最早会话。全局容量不足返回 503，不消耗注册邀请。每次使用都复核账号及凭据版本。
- 登录和注册按规范化账号每分钟合计最多 10 次，密码计算最多同时 2 个，含等待最多 6 个，过载返回 429。Nginx 独立限制登录、团队和退出入口。
- 请求体须有唯一有效的字节长度，允许同步与退出使用空体。服务不接受传输编码和短读，超限为 413，读取超时为 408。三个服务每进程最多同时处理 32 个请求，连接空闲超时 15 秒，收到停止信号后最多等在途 HTTP 请求 30 秒。后台采集仍使用原有任务锁。
- 成本表限制 700 KB、少于 100 个 ZIP 条目，XML 合计最多 12 MB、20 万节点、64 层。只读取普通存储或 Deflate 工作表。缺失单元格坐标时按上一列顺推，重复或错行坐标会拒绝导入。
- 助手保持 70 秒总预算。超时后仅提示重试并尝试中止已建立的请求，后台工作退出后释放槽位。系统 DNS 解析和尚未取得套接字的连接仍受底层时限影响。

## 成员与店铺

已登录的工作台入口为脚本和样式添加内容版本参数。主脚本的预加载地址与执行地址相同。成功读取 `/me`、`/accounts/data` 和单店 `/shop/{id}/desk/summary` 时，响应头 `X-Desk-Version` 标明当前页面版本，取值为 20 位十六进制字符。它只标识工作台资源，报表的 `snapshot` 和同步时间仍各自独立。成员和业务响应继续使用 `no-store`，静态文件仍需鉴权。回环发布检查对原始模板和脚本核对文件摘要。

浏览器在加载汇总、切回前台和定时复查时检查版本。版本变化时保持店铺和日期，重载空闲的总览，防止旧脚本处理新摘要。正在填写内容或处于成本、商品编辑等页面时提示保存后加载新版。同一浏览记录一分钟内最多自动重载一次，避免缓存异常引起反复刷新。

`/accounts/data` 的已就绪店铺可带 `reportVersion`，与同店 `summary.snapshot` 采用相同算法，反映账本和业务日变化，支持没有新同步任务的成本修订。该值不能用于授权。经营分析接口 `/desk/v1/decisions` 的每家店包含 `snapshot` 和 `home`。后者的 `version=1`、`current` 和 `prior` 分别指定格式、本期及相邻等长上期的发布资格。网页总览只采用与当前摘要同版本、覆盖全部选店且两期完整的建议。旧版响应没有发布信息时不能放行首页。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /`、`GET /desk`、`GET /accounts` | 工作台 HTML |
| `GET /me` | 返回 `role`、表示是否属于主空间的 `primary` 和服务端北京业务日 `today` |
| `POST /login`、`POST /join` | 登录、预览邀请或加入。加入以服务端核实的邀请类型为准 |
| `GET /team/api`、`POST /team/api` | 查看成员与邀请，操作包括 `invite_merchant`、`invite_staff`、`revoke`、`disable` |
| `GET /accounts/data` | 本空间店铺数组，含 `id`、`label`、`status`、`message`、`mall` 等字段，部分状态按需附带 |
| `GET /accounts/overview?day=YYYY-MM-DD` | 旧版单日概览，缺项时注意合计是否可用 |
| `GET /accounts/manage` | 店主使用的店铺管理页 |
| `POST /accounts/add` | `{}` 新增，携带 `id` 时继续已有店铺的授权。受理后返回 `202` 和登记 ID |
| `POST /accounts/remove` | 传 `id`，成功返回 `200` 和 `{}`。从列表移除，历史记录保留 |

同一工作空间一次只允许一个绑定窗口。不同空间可同时绑定，显示编号取自服务端分配的唯一浏览器端口，各有单独的显示授权和本地套接字。工作空间从登录成员取得，前端不能指定显示编号或端口。确认店铺身份时仍须跨空间排除已登记的同一平台店铺。登记、移除和店铺操作在 Linux 和 Windows 使用文件锁，锁不可用时拒绝写入。

独立邀请创建空空间，内部邀请需确认 `share=all_shops` 并选择 `operator` 或 `viewer`。不要以内部邀请代替独立商家入驻。

## 单店读取

生成摘要、明细、核对数据、成本表或导出后，在发送前再次核对登记店铺、工作空间、可用状态、平台店号和名称。读取期间移除、失效或改绑时返回 404，丢弃原报表。多店比较组装完成后、助手请求外部服务前及返回前同样检查本次选中的绑定。已返回给客户端的内容无法靠服务器撤回，切换范围时客户端须丢弃旧请求结果。

以下路径均加前缀 `/shop/{id}`，例如 `GET /shop/{id}/desk/summary`。

| GET 后缀 | 用途与结构 |
| --- | --- |
| `/desk/summary` | `label`、`first`、`today`、`days`、`coverage`、`stamps`、`warnings`、`sync`、`signals` 等。日期范围从响应读取。`snapshot` 是同店数据版本的非空字符串，仅作相等比较 |
| `/desk/summary` 的 `home` | `version=1`。`ready` 列可用于经营总览的已结日期，`blocked` 按日期列处理类别与领域，如 `collect.refund`、`owner.cost`。两组互斥且覆盖全部已结日。只有选定的全部日期和店铺明确通过，且没有正在写入的任务，才生成新首页。详细核算结果见 `days` |
| `/desk/summary` 的 `inspection` | 当前店铺从 `first` 到 `through` 的已结日检查。`expected` 等于 `verified`、`beforeCost`、`incomplete`、`replayConflicts` 四类天数之和。今天不计入。`missing` 按来源列缺口天数，`causes` 按处理类别列受影响天数，两组均可重叠，不可相加 |
| `days[].accounting.replay` | `verified` 逐项相符，`beforeCost` 仅核到扣商品成本前，`incomplete` 依据未齐，`conflict` 复算不符，`open` 当日未结。与 `profitConfirmed` 配合判断，旧响应缺此字段不能直接推定通过。已结日未确认时，工作台摘要统一返回 `profit=null`，今日暂估仍单列。经营日报 CSV 末尾追加「明细复算」，不移动旧列 |
| `/desk/summary` 的 `productTraffic` | `goods` 为已有流量行的实物商品数，包含当前已下架的实物。`adjustments` 为单列的补差价链接数。`unpublished` 为当前已下架且经核实昨日未披露的商品数。`published` 为披露访客及浏览量的行数。`waiting` 表示商品流量有待复查项。未披露的指标保留空值 |
| `/desk/summary` 的 `days[]` | `orders` 为展示单数，`orderSource` 可为订单明细、订单增量、交易日报或待核。`reportedOrders` 为日报单数，`detailOrders` 为可用订单记录单数，未采全时为空。使用交易日报补充展示时 `available.orders` 仍为假，`income`、`cost` 和 `profit` 留空 |
| `/desk/items` | 一次返回 `items`、`returns`、`traffic`、`goods`、`products`、`adproducts`、`campaigns`、`catalog` 等表。`causeAdvice` 将去除首尾空白的退款成功原因映射到抽查建议，空原因用「原因未提供」。商品盈亏、售后原因及 SKU 退款分析仅在本响应与同店 `/desk/summary` 的 `snapshot` 均存在且相同时计算，缺失或变化须刷新后复核 |
| `/desk/{section}` | 读取下表中的明细，常用结构为 `fields` 列名与 `rows` 二维数组。执行历史独立生成 |
| `/desk/export` | 店主下载整店 ZIP 报表包。与浏览器导出当前筛选表格的范围不同 |
| `/status` | 单店同步状态。部分完成时可带 `notices` 字符串列表和 `sourceProgress`。后者包含已结日截止时间 `through`、总天数 `total`、综合核验通过天数 `passed`、各来源覆盖天数 `rows`，可代替首条说明展示。六项来源行不能单独证明退款扣账完整。上次任务部分完成时，当前资料覆盖与已确认利润天数由当次巡检另行说明。无提示时展示 `message`。原始 `ok`、`failed`、`revision` 不变 |
| `/desk/costs`、`/desk/costtemplate` | 店主读取成本账本、下载 XLSX 模板 |

| 分区 | `section` |
| --- | --- |
| 交易与核验 | `trade`、`evidence`、`daily`、`orders`、`changes` |
| 商品与流量 | `traffic`、`products`、`goods` |
| 推广 | `adproducts`、`ads`、`adjustments` |
| 退款与售后 | `returns`、`exceptions`、`care`、`refundstages`、`refundlinks` |
| 资金 | `cash`、`receipts`、`subsidies`、`marketing`、`marketingflows`、`orderchecks`、`pending`、`aging`、`balance`、`limits`、`fundchanges`、`deposits`、`moves`、`expenses` |
| 数据健康与任务 | `sources`、`history` |

下列单店只读表通过现有 `GET /shop/{id}/desk/{section}` 提供。按登录成员在本工作空间内的店铺权限读取，覆盖近 90 个北京时间自然日。列名带 ¥ 的金额为整数分，原始编号按文本处理。旧版服务可能不提供这些表。客户端遇到缺表、缺店或缺日应提示不可核实，不补零。

| 表 | 每行所指及核验范围 |
| --- | --- |
| `orderchecks` | 本店一个订单号一行，按需构建。返回核对日、状态、原因、成交与回款分项、退款与退券分项、补贴、售后编号及对账编号。无单号流水单独查 `marketingflows` |
| `marketing` | 每日一行。订单优惠按成交日，券和平台补贴按入账日。`coverage[day]` 内 `orders`、`coupon`、`platform` 分别控制三项，`ledger` 表示资金日记录完整，`bills` 表示两种资金项目都可汇总 |
| `marketingflows` | 一笔原始流水一行，金额保留正负号。同单售后编号只供追溯。缺少活动结算凭据时不标注具体活动 |
| `refundstages` | 每日合计、五类成功退款和待核各一行。`coverage[day].refunds` 指成功售后的单数、金额与来源已核，已核本金与退券各自允许为空。合计不能再与分组相加 |
| `refundlinks` | 每个窗口内有成功日的成功售后一行。按完成时点归类，同单累计本金可含窗口前已核售后。同单优惠与流水金额可在多行重复 |

上述表在整店 ZIP 内固定为 27 退款分类、28 退款订单关联、29 营销补贴、30 补贴流水、31 逐单对账。CSV 金额为元。逐单数据沿用工作台整表接口，客户端按日期和单号筛选。核验汇总及 `/checks/data` 不新增这些逐单凭据。详见[核验规则](RECONCILIATION.md)。

`items` 响应另含 `components` 表。每行依次是成交日、订单号、商品 ID、SKU、商品名称、规格和件数。只列当前店已核实的多规格组成，金额与成本仍由成交订单整单返回。多规格同一商品时，订单保留商品 ID，SKU 留空。跨商品时两列都为空，以同一店和同一订单关联组成。旧快照缺少组成时，不能把未分配的销售额当成零。

窗口内有已核实的组成行时，整店 ZIP 追加 `32 多规格订单组成.csv`。原表编号、列序和金额单位不变。`returns` 的 SKU 关联依据可为「多规格订单，已匹配原商品行」或「多规格整单退款」。后者不指定任一 SKU。SKU 日报保留已知件数，未分摊的金额为空。

`days` 中单行的**部分字段示例**，合成数据表示已知成交为零，推广费已知，另有待核项。真实响应含更多字段。

```json
{
  "day": "2026-01-08",
  "orders": 0,
  "income": 0,
  "gmv": 0,
  "spend": 800,
  "profit": null,
  "gaps": ["退款日报待核"]
}
```

客户端按 `fields` 解释每一行。`gmv`、`income`、`cash` 分别对应支付额、成交订单实收和货款入账。`estimated`、`incomeEstimated`、`gaps` 要随金额展示。商品盈亏、订单核算和多店环比等页面由已有响应派生，页面名不能直接拼成接口路径。

## 单店写入

以下 POST 同样加前缀 `/shop/{id}`。

| 后缀 | 输入及结果 |
| --- | --- |
| `/sync`、`/sync/full`、`/sync/today`、`/sync/repair` | 常规、完整、今日、补采。店主或操作员可发起。`202` 表示已受理，忙时返回 `409`。结束后检查分步状态与逐日覆盖 |
| `/desk/care` | 店主提交 `ref`、`signature`、`revision`、`action`、可选 `memo`。签名取自当前店的 `care.signatures[ref]`，版本取自行末。`post` 提交 `day`、`recovery`、`extra`，金额为非负整数分。`undo` 撤销 |
| `/desk/purpose` | 店主提交 `bid`、`signature`、`revision`、`action`、可选 `memo`。`post` 指定 `purpose` 为 `business` 或 `transfer`。`undo` 撤销 |
| `/desk/costs` | 店主预览或确认成本版本，见下节 |
| `/desk/costtemplate` | 店主提交当前成本版本和 SKU 列表，只读下载分组后的 XLSX |

`/desk/care` 和 `/desk/purpose` 的请求体各限 4096 字节，成功返回 `{}`。提交和撤销都需要原始凭据的签名与人工版本。任一变化时需重新加载核对。售后签名包含售后编号、订单、类型、状态、完成日、申请日、件数、金额和退券。签名用于检查版本，权限由服务端核验。

### 旧版单店净费用

`GET /shop/{id}/profit/data` 的 `fees` 保持原结构，`feeRevisions[day]` 包含最新整数 `revision` 和布尔值 `canUndo`。查无版本时用 0。即使撤销后不再有手填金额，仍要使用最新版本号。旧库首笔改动以操作当时的手填金额为起点。

店主使用同源 `POST /shop/{id}/profit/save`，请求体小于 8192 字节。传入 `kind=fee`、`day`、`amount`（元，允许负数，最多两位小数）、`revision` 和 `memo`（变更依据，去首尾空格后 1 至 200 字）。撤销最近一次手工登记时传 `kind=feeUndo` 并省略金额。成功返回 `{}`。缺版本、版本过期、重复撤销、账本与日志不符均返回 400。提交前核对店号、空间及操作锁。公网页面的操作者由网关根据已验证的工作空间及唯一店主确定，忽略请求体内的身份字段。旧页面需刷新后操作。

### 成本预览与保存

`GET /shop/{id}/desk/care` 的 `zeroReturns`、`zeroReships` 标明当前工作空间的两条售后规则。`defaulted` 只含本次响应中采用默认值的售后编号。采用默认值无需提交表单，不产生逐笔人工修订。例外仍按原始签名、当前版本和实际日期提交。平台账单金额不随例外改写。请求不能自行指定工作空间或打开默认规则。

补差价 SKU 的 `catalog[].supplement` 给出已识别订单数、实收分数、首次成交日、首个可计费订单号 `anchor` 与日期 `anchorDay`，原归属发货前全退时重新确认。`denomination` 是每个计价单位的分数。`op=set` 传 SKU、首次成交日和 `charge`，`none` 对应 `price="0"`，`once` 表示整个 SKU 的一次性总成本，`order` 表示每单新增费用，价格以元输入。Excel 的 D、E 两列留空，禁止将面额写成普通件价。`items.supplements` 标明金额单位的订单号。`items.denominations` 按商品 ID 列出店主标记的面额，原专用链接按每件 1 分显示。

同一成本接口的规则变更均须使用店主身份、单店版本、预览票据和保存确认，可在变更记录中撤销。

- `op=bundleFees` 提供 `day` 和 `mode`。`strict` 要求同一项按单费用一致，`max` 分别取最高运费与最高包装费，`bundleFees` 按生效日期列出规则。已登记整单总额优先。
- `op=supplementLink` 提供本店 `linkCandidates` 中的 `goods_id` 字符串与整数 `denomination`，只接受逐笔匹配的 1 或 100。标记对整件商品历史及今后成交生效。已标记的商品列于 `supplementLinks`。撤销时先撤销后续补差价成本。

1. 读取 `GET /shop/{id}/desk/costs`，取得 `today`、`catalog`、`orders`、`versions`、`log` 和 `revision`。
2. 向同一路径 POST 预览。示例中的版本、日期和 SKU 都是占位值。`12.34` 表示每件 12.34 元。

```json
{
  "action": "preview",
  "op": "set",
  "revision": "example-revision",
  "rows": [{"sku": "123456", "day": "2026-01-08", "price": "12.34"}],
  "memo": "采购价调整"
}
```

3. 显示响应的 `changes` 和 `impact`。用户确认后保留同一组业务参数，改为 `action=commit`，附带预览返回的 `ticket`。服务端重新验证，成功返回 `saved` 和 `impact`。
4. 版本变化或预览失效时重新加载、预览和确认。禁止自动重复提交旧操作。

`op` 还支持 `adjust` 按 `percent` 调整全部成本或采购价，`order` 按订单号指定 `actual`、`ship` 或 `default`，`undo` 按 `event` 撤销允许撤销的记录，`import` 批量导入。成本请求体上限 1,000,000 字节，导入文件解码后上限 700,000 字节，每批最多 2,000 行。

多规格订单在 `orders` 中返回一条记录，`sku` 为空，`qty` 为合计件数。可选 `items[]` 仅列 `goods_id`、`goods`、`sku`、`spec` 和 `qty`。`missingSkus` 列出缺少有效单价的规格，`costReason` 说明何时需整单总额。整单按 `op=order`、`sn`、`mode=actual`、`total`（元字符串）登记，`mode=ship` 提交 `dispatch` 选择发货日版本，`mode=default` 恢复默认。预览和保存均验证同店订单、组成与履约证据。`locked` 非空时禁止修改。缺失单价和显式零成本分开处理。

### 成本表下载与回传

`GET /shop/{id}/desk/costs` 返回的 `catalog` 已按商品和规格排序。每个 SKU 附带字符串 `goods_id`、展示分组键 `group`、缺成本的订单数 `missing`、件数 `qty` 和最早缺项日期 `first`。没有缺项时日期为空。展示键不能作为成本写入键。

- 店主可用 `GET /shop/{id}/desk/costtemplate` 直接下载本店全部 SKU。按选择导出时向同一路径发送同源 POST，请求体仅包含 `{"revision":"example-revision","skus":["123456","123457"]}`。每次选择 1 至 2,000 个本店 SKU，使用字符串 ID。版本过期、重复或未知 SKU 均返回 400。导出接口拒绝提交变更，响应禁止缓存。
- 工作表前六列沿用旧版顺序，分别为 SKU ID、商品名称、规格、生效日期、综合单价（元）、店铺 ID。新增 G 列商品 ID 和 H 列最早缺成本日。只填 D、E 两列，日期可用 Excel 日期或 YYYY-MM-DD，金额非负且精确到分。留空两列跳过该行，价格 0 按零成本处理。编号按文本保存。
- 上传时向 `POST /shop/{id}/desk/costs` 发送 `action=preview`、`op=import`、当前 `revision` 及 `file`（原文件的 Base64 文本，不含 data URL 前缀）。服务端解析并校验店铺、商品、SKU、日期、金额与重复项。有误时返回表内行号和原因。旧版六列表格和 CSV 仍可用。确认时带上相同文件、版本、备注和预览返回的 `ticket`，改为 `action=commit`。变更在本店锁和单次事务中保存。

详情页与工作台 CSV 导出将含前导空白的公式字符串和十二位及以上的纯数字标识按文本处理，保留正常负数和小数的数值形式。导出只取当前成员授权的数据。

## 错误处理和兼容

先判断 HTTP 状态与响应类型，再读取内容。登录过期可能跳转登录页或返回 `401`。常见的 `400` 表示参数或版本无效，`403` 表示权限或来源不符，`404` 表示店铺不可见或路径不存在，`413` 表示请求过大，`503` 表示数据暂不可读。旧路径可能返回 HTML 或空对象。遇到超时先核验写入结果，避免重复调整金额。

## 经营决策和问答 v1

以下接口由现有 Web 工作台处理，沿用成员登录和店铺范围。所有已授权报表角色均可读取。服务端从当前工作空间的就绪店铺解析登记 ID。空列表、重复、越界或不再可见的 ID 会被拒绝。只读查询不启动采集。跨端开发可复用相同结果结构，独立 `/api/v1` 试点另行验证。

| 方法与路径 | 契约 |
| --- | --- |
| `GET /desk/v1/decisions?shop={id}&shop={id2}&from=YYYY-MM-DD&to=YYYY-MM-DD` | 重复 `shop` 选择多家店。日期同时传入或同时省略。默认昨天及此前六日，选期须在含今天的 90 天内 |
| `GET /shop/{id}/desk/stock` | 最新库存、规格、在售、单买与拼团标价。`fields` 和 `rows` 格式。商品近 30 天销量不能按规格重复累加 |
| `GET /desk/v1/assistant` | `version`、`standard` 和 `deep`。可用性按服务配置、店主授权、角色和剩余额度过滤。保留 v1 的 Provider、Model、`deepEffort` 和 `deepFallback` 字段，型号为空串，备用线路为空值。客户端只展示模式和可用状态 |
| `POST /desk/v1/assistant` | 同源 JSON，携带 `X-Dashboard: sync`。请求体最多 16,384 字节，问题及可选的上一轮问题各不超过 500 字 |

决策响应的 `selected` 和 `covered` 是请求店数和已读取店数。`missing` 列不可读的店铺与原因，非空时暂停跨店汇总。`asOf` 表示此次生成时间。`comparison` 为场景 1，`shops` 含每店 `id`、`label`、`first`、`last`、`priorFirst`、`priorLast`、`stamp`、`totals`、`progress` 和 `cards`。`totals.current`、`totals.prior` 是两期核验结果，金额单位分，未知值为 `null`。单独查询今日可含暂估 `progress`。

上期与本期均包含首尾日，天数相同，上期结束日为本期开始日前一天。客户端逐店核对两期起止日期。日期错位时暂停比较，不能用错误区间计算变化额。

每条判断提供 `id`、`name`、`status`、`fact`、`action`、`basis`、`evidence`、`sample`、`check`、`target`、`query` 与 `impact`。`target` 为工作台页面和标签，`query` 为可选明细筛选。`impact` 只表示该条已知的金额或差额，不能跨条目求和。场景 ID 与[路线图](ROADMAP.md)中 17 行的顺序一致。

**在线问答设置**。默认关闭。仅店主可从同一 GET 的 `access` 读取授权版本 `revision`、开关 `enabled`、月度请求上限 `monthlyLimit` 和本月已用 `used`。旧字段 `providers` 仅反映有效服务授权。每次问答后仅店主另收到最新的 `modelStatus`，与 GET 同结构。运营可使用已开通的在线问答，只读成员只收到提示及可用的报表入口。

店主从同一 POST 提交 `{"action":"access","revision":0,"enabled":true,"monthlyLimit":100}` 可保存第一版授权。后续须带最新版本，过期返回 `409`，非店主返回 `403`。每月上限为 1 到 1,000,000 的整数。停用时传 `enabled=false` 和上限 0。旧客户端可用 `providers=["deepseek"]` 或空列表替代开关，不能同时传两种字段。拒绝其他服务商和复用仅授权旧服务的记录。按北京时间自然月和工作空间共享，变更不清零。每次尝试和追加查询都单独检查服务商、型号与配额。费用以服务商账单为准。

问答请求示例使用虚构的登记 ID。

```json
{
  "shops": ["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"],
  "question": "最近7天推广消耗怎么变了？",
  "mode": "auto"
}
```

`mode` 支持 `auto`、`standard`、`deep`，可选 `from`、`to` 和 `previous`。问题里明确的今天、昨天、近 7 天或近 30 天可覆盖筛选日期，客户端应显示实际返回的 `first` 和 `last`。`kind=answer` 时 `answer` 是经校验的在线正文，`legend` 是店铺代号对照，`warning` 是单列的经营提醒。`kind=notice` 时 `answer` 只含状态说明。`provider=local` 只用于兼容 v1 提示。`model` 固定为空串。界面不展示 `provider`、`model` 或旧版 `reason`。只按纯文本展示正文。`sources` 中每条来源包含 `shop`（跨店为 `null`）、`scene`、`title` 和 `target`。无权限、超时、范围不完整或今日未结时保留可读依据，不生成替代回答，不切换服务。提示不能覆盖上一次有效追问范围。

单店扩展 `insights` 提供 18 到 28 号判断，食糖相关店铺另有 29 号。卡片增加 `priority`、`owner`、`stop`，数值小者优先，100 不进入首屏推荐。`hold` 表示暂缓增长实验。`book` 含 `mall`、`revision`、`profile`、进行中的行动、最近 12 个结束行动、最近 100 条观察记录。来源保留旧 `scene`，新端优先取 `detailScene`，可读取 `query`。支持近 N 天、上月、上周、月份、完整 ISO 日期与上轮追问。

助手解析出范围后返回 `context`。追问可同时传 `previous` 和上一轮的 `context`。后者只含本次提问选中店铺的子集 `shops`、实际起止日期 `from` 和 `to`、规格筛选字符串 `selector`（无筛选时为空串）。服务端每轮重新校验店铺权限，按问题明确指定的范围更新条件。需要澄清时可能没有 `context`。切换页面选店、日期或会话后清空追问状态。

决策卡、跨店比较与助手来源增加 `evidenceHash`，为店铺集合与卡片依据的 SHA-256 小写十六进制摘要。客户端匹配卡片时同时核对选期、店铺、场景、目标、`query` 和摘要。摘要用于识别依据变化，不能作为权限凭证。详见[商品建议与问答复核](OPS_CHECKS.md)。

跨店依据的店铺集合以回答中已校验的 `context.shops` 为准。选期或店铺集合与页面不同，按回答的实际范围重新读取决策后核对摘要。标记 `supplemental=true` 的依据包含补充查询，摘要额外绑定查询名称、日期、筛选词和结果，不能直接跳转到同场景的普通卡片。追问应原样传回 `selector`，其中 `商品id:202` 与 `sku:202` 分别约束商品和规格。同时指定两项时按交集读取。

`POST /desk/v1/action` 使用同源 JSON 与 `X-Dashboard: sync`，最多 8192 字节。必填 shop、mall、revision、op。服务端校验空间、登记与店铺号，比较最新版本。成功返回新版本。版本冲突时返回 `400` 并提示刷新，店铺号变化时返回 `409`。收到版本冲突或未确认写入结果时先重取档案核对，不自动重发。

| op | 角色 | 主要字段 |
| --- | --- | --- |
| profile | 店主 | state、goal、resume、budget、loss。后两项可为 null，单位分 |
| observe / withdraw | 店主 | kind、source、sku、day、match、value。价格按分，百分率按基点。撤回用 id |
| plan | 店主或运营 | scene、owner、title、metric、direction、target、stopRule。目标按分、笔或人次 |
| review | 店主或运营 | id、status、note。可提前停止，正式复盘需完整观察期 |

只读成员可查看本店记录。系统不会改价、投放或写入账目。

## 只读 API 试点

[`backend/api.py`](../backend/api.py) 默认不启动，未接入生产网关。API 使用与 Web 一致的成员账号、角色和工作空间规则，登录状态彼此独立。登录和退出只改变 API 进程内存。成员库、店铺注册表和经营数据库始终只读。邀请、停用、修改成本和发起同步仍走 Web。

### 本地验证

在仓库根目录使用独立 Python 3.12 虚拟环境。单元测试会自行创建临时数据库，不需要预先配置账号。

```sh
python -m pip install -r backend/requirements-test.txt
python -B -X utf8 -m unittest discover -s backend/tests -v
```

手动启动示例适用于 Linux。请使用同一测试环境中的合成成员库和店铺副本。`PDD_API_MEMBERS` 指向成员库文件，`PDD_API_ACCOUNTS` 指向包含 `registry.db` 和各账号子目录的目录。两者的工作空间 ID 必须对应。不要使用线上凭据或正在采集的目录。

```sh
export PDD_API_ACCOUNTS=/tmp/pdd-demo/accounts
export PDD_API_MEMBERS=/tmp/pdd-demo/members.db
python -m uvicorn backend.api:create_app --factory --host 127.0.0.1 --port 18991 --workers 1 --no-proxy-headers
```

原试点配置 `PDD_API_TOKEN` 与 `PDD_API_WORKSPACE` 已停用。只提供旧配置无法启动。旧注册表无 `workspace` 列时拒绝查询，不自动迁移。

以下认证说明适用于[配套维护版本](SECURITY_UPGRADE.md)的独立 API 适配器。主管理员独立于成员库。默认只启用成员库中的账号，包括独立商家店主。需要测试主管理员时，可在提供 `libcrypt.so.1` 与 `crypt_ra` 的 Linux 环境额外指定 `PDD_API_ADMIN_FILE`，使用与 Web 相同的单行测试凭据格式。Windows 测试用替身验证此适配边界，真实系统校验需在目标 Linux 环境另测。

### 登录与权限

1. `POST /api/v1/auth/login` 提交 JSON 字符串字段 `username` 和 `password`。请求须带 `Content-Length`，最大 4096 字节。成功返回 `access_token`、`token_type=Bearer` 和以秒计的 `expires_in`。不要把密码或令牌放进 URL、日志、示例或版本库。
2. 后续请求使用 `Authorization: Bearer <access_token>`。客户端不能指定角色或工作空间。服务端每次查询重新验证身份。成员停用、所属独立店主停用、角色或空间变更、凭据变更时，原会话下次访问失效。
3. `POST /api/v1/auth/logout` 撤销当前 API 令牌，返回 `204`。客户端清除本地令牌和本账号缓存。其他设备与浏览器会话保留。

会话最长 12 小时，服务端只保留令牌摘要与身份快照。会话与限流均在单个进程内，重启后需重新登录。每个客户端地址每分钟最多尝试登录 10 次，最多同时验证 2 次，进程最多保留 4096 个有效会话。此配置仅供单进程试点。

| 已登录接口 | 店主 owner | 操作员 operator | 只读成员 viewer |
| --- | --- | --- | --- |
| `GET /api/v1/auth/me`、`POST /api/v1/auth/logout` | 允许 | 允许 | 允许 |
| `GET /api/v1/shops`、`GET /api/v1/shops/{shop_id}/coverage` | 本空间 | 本空间 | 本空间 |
| `GET /api/v1/members?limit=50&offset=0` | 本空间 | 禁止 | 禁止 |

`/auth/me` 返回 `id`、`username`、`workspace`、`role` 和 `permissions`。权限只描述已开放的 API。操作员和只读成员当前都可查询店铺和覆盖，操作员在 Web 仍可发起同步。以下是合成的身份响应。

```json
{
  "id": "11111111111111111111111111111111",
  "username": "示例店主",
  "workspace": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "role": "owner",
  "permissions": ["shops:read", "coverage:read", "members:read"]
}
```

`/members` 返回同空间内除本人以外的成员，含已停用成员。每项只提供 `id`、`username`、`role` 和 `active`。按创建时间倒序、ID 升序，`limit` 为 1 至 100，`offset` 从 0 开始。即使主管理员登录，也只返回主空间同事，不列其他独立商家或邀请。

### 经营数据与错误

| 方法与路径 | 返回范围 |
| --- | --- |
| `GET /api/v1/shops` | 当前空间的店铺数组，每项包含 `id`、`label`、`status`，包括绑定中的店铺 |
| `GET /api/v1/shops/{shop_id}/coverage?day=2026-01-02` | 传入列表中的登记 ID 和北京时间业务日，按来源返回 `detail_coverage` 记录 |

覆盖查询只接受一个 `day`，格式为有效的 `YYYY-MM-DD`。缺失、重复、时间戳、带时间或时区的值均返回 `422`。服务端读取数据前后都按工作空间、登记 ID、平台店铺号和就绪状态核对店铺。中途移除或不再属于该空间时返回 `404`，平台店铺号变化或不再就绪时返回 `409`，均不返回来源数据。

以下为合成的覆盖记录示例。

```json
{
  "shop_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "day": "2026-01-02",
  "sources": [
    {"kind": "daily", "status": "partial", "row_count": null, "updated_at": "2026-01-03T02:00:00+00:00"}
  ]
}
```

`updated_at` 保留来源更新时间及原时区。`row_count` 是来源记录条数，不能当作成交订单数。空数组表示没有覆盖记录，不能推断采集完成、零成交或利润为零。查询不会刷新数据或返回原始消息和订单。

`complete` 表示该来源在采集时满足字段要求。日内快照也可能为 `complete`，已结日仍须检查发布时间、明细和核验结果。SQLite 只读连接打开 WAL 模式的副本时可能生成日志和共享内存辅助文件。需要目录完全不变时，使用已经完成检查点且切回常规回滚日志模式的静态副本。

`401` 表示登录失败或需重新登录，`403` 表示角色无权访问，`404` 表示店铺不存在或不在本空间，`409` 表示店铺未就绪，`413` 表示登录请求长度不合要求，`422` 表示参数校验失败。`429` 时按 `Retry-After` 等待。`503` 表示身份服务、数据或会话容量暂不可用，稍后重试，禁止触发全量采集作为补救。

## 决策明细与售后

`/desk/v1/decisions` 的店铺 `insights` 保持原有编号。第 26 项的 `peer.rows` 提供日期、指标、店铺、同层均值、优秀值和采集时间，成交转化率为小数。第 27 项的 `competition.rows` 含标题、分计展示价、热度和品类匹配标志。查看 `outsidePeriod` 判断选期外快照，缺失与零分开。

店铺摘要以成功日返回 `refundCases`、`debited`、`refundCoupon`、`refundPending`。以资金日返回 `cashRefund`、`cashRefundCoupon`、`shippingCompensation`、`cashback`、`subsidy` 和 `experienceFee`。金额用分，未核实保留 null。整单退券明细 `ordercoupons` 用于追溯，已包含在资金日退券，切勿再减一次。

## 支付与成交核对

单店经营概览的 `days[].payment` 和「支付与成交核对」表使用同店、同日的[支付凭据](PAYMENT_EVIDENCE.md)。`reportedAmount` 为交易日报支付额，`paidAmount` 为按支付日去重的订单合计，`amountDelta` 按明细减日报计算，单位均为分。对应单数为 `reportedOrders`、`paidOrders`、`orderDelta`。任意一侧缺失时相应差额为 `null`。只在 `verified` 为真时展示跨日分流，不得将摘要的支付单数作为当天成交单数。商品流量表在原列后增加订单支付件数、支付日差异和核验说明。商品未披露且无对应交易时保留空值。

`payment.verification` 表示当前证据的状态。`verified` 已核实，`missing` 缺有效覆盖，`discount_pending` 缺逐单优惠明细，`platform` 等待成交，`conflict` 凭据不一致。`discountPending` 为待取的优惠笔数。`summary.discountProgress` 在存在采集记录或需补查时给出当前涉及的支付日数 `days` 和订单数 `remaining`，按读取时的有效凭据计算。

日报低于支付明细而成交依据逐单核实时，`payment.verification` 为 `settled`，`verified=false`，`settlementVerified=true`。`settledReceipts` 按成交日列出日期 `day`、订单数 `orders`、买家回款 `buyer`、券入账 `coupon`、实收 `total`、日报原金额 `reported` 和价款凭据。跨日或有未发货全退时，`bridge` 按 `sameDay`、`laterDeals` 和 `priorPaid` 区分订单数、回款分项与全退分项。`reversed` 只取该成交日全额冲销，不能当作现金。`receiptDelta` 等于成交实收减实收回款、券入账和全退冲销。保留原金额差 `amountDelta`，不填 `remainingDelta`。`available.paymentProof` 仅表示核算依据充分。工作台及整店导出的经营日报和支付与成交核对表列出买家回款、券入账、回款差额和未发货全退冲销，只有凭据成立时才显示。

支付核验通过后，`sameDayAmount`、`laterDealsAmount`、`noDealRefundAmount` 分别为同日成团、后续成团和未成团退款的支付额。`sameDayIncome` 和 `priorPaidAmount` 分别为当日付款和以前付款的成交实收。金额均为整数分。`remainingDelta` 为核对后差额，`amountDelta` 保留原值。仅在逐单营销优惠核对通过时增加商品总价 `goodsTotal`、邮费 `freight`、满件折扣 `multiDiscount`、满减 `thresholdDiscount` 和商家营销优惠 `marketingDiscount`。未核通过时核对后差额留空。

### 经营利润的逐日依据

工作台 `summary.accountingRules` 返回规则版本、分类字典 `kinds` 及按领域组织的 `domains`，每项给出名称、依据、页面和明细标签。`days[].accounting` 包含以下字段。独立只读 API 的响应模型保持原有边界。

| 字段 | 解释 |
| --- | --- |
| `state` | `verified` 为利润确认，`open` 为当日未结，`blocked` 为缺少依据或凭据不符。统计时仍使用 `profitConfirmed`，禁止把部分日期小计当成整期利润。 |
| `paymentBasis` | `direct` 为支付直接核实，`discount` 为逐单营销优惠解释差额，`settlement` 为逐单回款核实经营实收，`legacy` 为历史成交依据，`unverified` 为支付未核实。支付已核实的日期仍可能缺少商品成本。 |
| `stops[]` | `domain` 指向核对领域，`kind` 区分 `collect` 同步补采、`platform` 平台处理、`owner` 商家补充、`conflict` 凭据不符，`reason` 给出该店该日的具体原因。同日可有多项。 |
| `reference` | 可选说明。仅缺商品成本时，可列出已核的扣成本前余额。两个推广来源金额冲突时，列出两者金额及相差方向。只供解释，严禁汇入利润或估算缺失成本。经营日报在末列同步导出「核算参考」。 |

`orderCost` 指向整单成本，只有店铺管理员可编辑。其他成员可查看订单核算明细。今日快照缺少完整资金与售后明细时，`before` 只含实收减已见退款和推广，`other`、`before_cost`、`profit` 均为 `null`。旧版手填平台费用时 `balanceBeforeOther` 仅表示扣除其他经营净扣款之前的参考余额。

`days[].cashIssues` 按原因给出未归类笔数，费用日报新增待分类收入与支出两列，支出为负。两者同时存在时原待分类净额留空。`receivableAsOf` 和 `cashCheckAsOf` 分别表示应收冲减、逐单回款沿用的有效观察时点，均不授予未结日整日覆盖。推广消耗核验和经营日报可展示 `marketingSpend` 总营销花费与 `settlementCoupons` 结算券花费，原文件未提供拆分时留空。经营日报另列支付分流金额、平台补贴退回、规则版本、处理类别与核对事项。新增列保留原列顺序。

## 日报发布时间与同步状态

工作台登录和打开摘要只读已落库结果。首次授权绑定成功启动全量采集，同店重新授权只刷新近况与缺口。成员可用的同步 URL、权限、任务版本与返回格式保持不变。公开入口不接收 `/sync/daily`，也不接受由客户端选择调度身份。调度使用原有的服务凭据，网关校验后按计划进入内部每日采集。手动全量仍可重新核实完整报表。任务记录中的“每日采集”显示实际执行步骤。仅缺商家成本不重复请求平台数据。

北京时间 03:00 前，只有昨日日报和可能尚未结清的今日日报待发布，且商品、推广和其他采集步骤均无失败时，任务状态返回 `waiting=true`、`ok=false`、`failed=[]`。页面提示 05:00 自动采集。该状态不会授予日报完整覆盖。旧日期缺失、权限受限、采集异常或其他步骤失败必须分别保留。支付金额差异采用逐日绝对值求和，只作核查提示，不计入收支。

## 退款完成日与资金扣账日

单店摘要的 `days[].receivableRefund` 是已计入核算退款的应收冲减，单位为分。来源不足或两套核算结果不一致时为 `null`。已核算日满足 `refund = debited + receivableRefund`。资金日支出仍以实际账单为准。未入账时 `returns`、`refundlinks` 和 `orderchecks` 的实际退款扣账与流水编号留空。退款分类只对已核实的单次应收冲减使用成功退款金额判定部分退款，分类汇总中的已核本金和退券只统计已匹配扣账的记录，核验列另列冲减笔数。

逐单对账新增「待日终」状态，表示可核对的当日回款或当日退款尚未日结。已核实的未回款部分退款在「待回款」下注明冲减应收。均不作实际入账确认。

`returns` 和 `items` 以及整店导出的「售后明细」「成交订单」各在末尾追加「应收冲减¥」，单位分。仅在售后编号、订单号、金额、日期与两套账本的整日冲减明细一致时提供。`items` 的商品毛利减去已核冲减一次，实际扣账列仍为空，后续实扣后换成实际扣账。`returns` 带来源快照，退款类型汇总按成功日、店铺和售后编号生成，客户可切换类型及导出当前统计范围。

`orderchecks` 的「待发布」表示昨日退款日报尚未发布且有该日相关记录。其他单据按明确标出的资金与退款核验截止日核对。待回款、待日终和待发布均不代表已入账。跨期原单只核本期回款，不增加本期成交或收入。

单店概览的 `days[].refundTiming` 用于解释跨期退款。返回空数组表示该日期没有跨日扣款，返回 `null` 表示暂不能完成逐笔核对。数组按售后完成日 `completed` 和资金扣账日 `posted` 合并，金额 `principal` 和 `coupon` 以分计，`principalCount` 和 `couponCount` 统计各自的流水条数。条目同时出现在取数窗口内的两个相关日期。计算选定期间的期前扣款只取扣账日一侧，计算期后扣款只取完成日一侧。跨日但两端均落在选定期间内的记录不调整期间总额。该字段不返回订单号或流水号。

## 商品运营 v1

`GET /desk/v1/operations?shop=<登记编号>&qty=1&view=all` 返回登录空间内一家就绪店铺的快照。数量为 1 至 1000000 件。view 可选 all、market、supply、studio、drafts、tasks、trials。market、trials、all 复算选品与测款，supply、market、all 读取批发快照。GET 不启动采集、模型或发布。金额为整数分，比例为基点，业务日按北京时间，缺项为 null。多店页面逐店请求并披露失败店。

`POST /desk/v1/operations` 为同源 JSON，请求头含 `X-Dashboard: sync`。请求带 shop、mall（平台店铺号字符串）、op 和 32 位小写十六进制 nonce。单次上限 64 KiB。同一店铺相同 nonce 和相同请求返回记录编号和原状态，参数变化会拒绝。拒绝未授权或失效店铺。切店后不应复用旧草稿。

| 操作 | 参数与作用 |
| --- | --- |
| estimate / draft | input 传商品和价格参数，catId、specId、templateId 为平台编号，singlePrice 为单买价，image 为正式首图 URL。estimate 仅预览。draft 可指定 ai 布尔值 |
| offer / archive / restore | offer 对象提交供应商、产品、规格、采购价、起订量、运费、交期、来源、有效期与核实标志。归档及恢复按 id |
| task / trial / feedback | 任务传 title、amount、detail。测款传 title、amount、goodsId、start、targetBps。反馈传试验 id、verdict 和 note |
| budget / scan / finish | limit 和 auto 控制每日任务审批额度和自动复核。scan 生成本地复核任务。finish 记录任务 id 和 result |
| rehearse / check / request / discard | 按草稿 id 申请演练、在线核验、申请正式上架或撤销 |
| approve / reject | 任务使用 id。草稿另传 kind=draft 和本次 approval。驳回需 reason。approve 仅能批准普通任务或演练 |
| confirm / review | 真实提交必须有 id、approval、fingerprint 和含店铺号的 confirmation。review 按 id 读取已保存的回执 |

viewer 只读。operator 可试算、制作、提交报价和申请、登记执行与反馈。预算、归档与恢复、复核扫描、审批、正式发布和平台查询限 owner。内部 `POST /shop/<登记编号>/operations/review` 只接受本机调度，外部网关不可调用。

## 单店竞品情报

`GET /desk/v1/operations?shop=<登记ID>&view=intel` 按成员工作空间解析单店，允许只读角色。响应沿用 `version=1`、`shop`、`mall`、`label`、`asOf`，新增 `intelligence`。其他视图不附带此报告。请求不联网采集、不写库。

- `summary` 汇总当前返回的追踪对象数、报价数、可比条数和提醒数。按渠道区分对象，不能当作跨店去重商品数。`sources` 含各来源状态和采集时点。
- `tracks` 最多 240 个对象，优先展示当日有效样本。`points` 按北京时间排列。价格和变化量为整数分。未知量为 `null`，销量须同时解释 `grade`、`period`、`salesUnit` 和 `salesLower`。`alerts`、`advice`、`gaps` 分列价格提醒、复核建议和缺口。
- `validation.coverage` 是本店已核成交覆盖。`history` 为历史份额验证，`reviews` 为事后评价构成对照。各自提供 `windows`、`groups`、`rows` 和均分基线。明细仅列绝对误差最大的 100 个规格与窗口组合，指标使用全样本。`headToHead` 限定两种方法共同覆盖的同款同周。WAPE 为比值，MAE 为件数。无有效分母时相应比值为 `null`。
- 只返回商品规格和统计结果，不返回买家信息、订单号、评价正文或授权配置。

买家端实测渠道使用 `channel=buyer` 和 `summary.buyer`。其中 `price` 是核实选中规格的一件拼单展示价，`listPrice` 为搜索页展示价，`perJin` 为可换算时的每斤价格。三项均为整数分。`conditions` 为观察时的优惠条件，`salesText` 为规格选项销量原文。S 级只表示有归属的下限，D 级买家样本没有可信销量。两者的 `delta` 均为空，`comparable` 均为假。

## 智能上新

沿用 `/desk/v1/operations` 的登录与授权。GET 传 `view=launch`，返回 `launch.runs` 最近 30 份方案、`catalog`、`trials` 和 `memory`。POST 仍需 `shop`、`mall`、`nonce`、`op` 以及原有同源校验。金额为分，比例为基点。

| op | 额外字段 | 结果 |
| --- | --- | --- |
| plan | input 包含 name、cost、goal，可传 unit、goalType、shipping、pack、risk、feeBps、daily、ad、promo、specs。另可传 facts 和 demo | 三套方案、样本、缺口及老品历史回放 |
| selectPlan | id、plan、units 数组，ai 可选 | 冻结本次规格与图文，修改需创建新方案 |
| launchDraft | id、title、variants、carouselGallery、detailGallery、verified | 本地多规格草稿。每项 units 为每份采购单位数，stock 为可售份数。可改 price、singlePrice、specId、image |
| launchTrial | id、goodsId、start、amount、targetBps | 仅创建待审批的测款任务，amount 为累计预算，targetBps 为目标推广费率上限 |

新方案及其草稿用 `sizeVersion=2` 标记整份数量解析规则。选品中 `specConflict=true` 表示历史品名、规格缺失或不一致，当前规格销量 `skuUnits` 留空。已向平台提交的正式商品，申请和批准测款时均须与本店已通过的商品号及审核回执对应。普通任务、测款申请和新品测款重试保持原范围、参数及各店 `nonce`。每店 300 份上限只统计活动草稿，历史回执仍参与防重。详见[商品建议与问答复核](OPS_CHECKS.md)及[发品与审核](PUBLISH.md)。

`GET /desk/v1/launch-photo?shop=<登记编号>&key=<摘要>` 只读本店已缓存图片，不接收外部 URL。具备上传权限时，店主可确认 `POST /desk/v1/launch-upload?shop=<登记编号>&mall=<店铺号>&run=<方案编号>`。同源、`X-Dashboard: sync`、`X-Confirm-Upload: yes`、`image/jpeg`，每张不超过 1 MiB。仅允许已选定且未保存草稿的非演练方案。平台未确认时先核实图片空间，不自动重试。

新方案用 `priceVersion=2` 标记逐分校验。旧方案返回 `historicalPricing=true` 供回看，沿用前需重新验证。优惠上限 `maxPromo` 表示从零到上限之间的每一分都满足目标。`maxAd` 是按当前优惠范围逐分测算的单笔推广上限，新品方案取拼单和单买都能满足的金额。两项上限不可同时套用。`sampleOrders` 是首款计划观察单数，`budgetOrders` 是本方案按单笔建议和日上限可覆盖的单数，不保证成交。金额和单数仍取原字段单位。非预设品类只纳入名称及规格一致的参考资料，筛选限制见 `market.gaps`。

## 对账、问答与商品运营的兼容字段

- 单店 `summary.days[]` 的 `available.dealConflict` 标出成交与实收来源的明确冲突。`adByProduct` 为按商品 ID 汇总的已核推广分值映射，空对象表示已核零消耗，缺少字段或 `null` 时不能据此推算零。只有整日核验通过才允许将映射之外的商品视为零消耗。
- 问答在已授权的选择范围中匹配可读和暂不可读的店名。指名店缺报、重名歧义和无法确认的日期范围返回本地解释，`sources` 为空，不调用模型。支持“12月11日到13日”和“12月11”。
- 自动识别的重量方案及确认请求的 `units` 可为精确到克的小数采购单位，手填 `specs` 仍为正整数。草稿库存是整份件数。`afterAds` 是商品毛利扣同期推广后的分值或空值，`stale` 标记无法复核的旧回放。`launch-upload` 失败且 `notSent=true` 时确认未发送，可核实授权后重试。其他失败仍需查回执。

### 单店差异明细

`GET /shop/{id}/desk/summary` 增加 `reconciliation`。字段顺序为日期、类别、状态、核对依据、金额/笔数、处理建议。每行是六个显示字符串，金额以元展示，计算仍使用原始接口中的整数分。只返回当前授权店铺，前端按所选店铺和日期组合，缺失的店铺显式提示。详情沿用原有单店授权接口，店主导出包附带差异明细。分笔回款表末列追加核验说明。

### 单店兼容入口与站点来源

成功读取 `/me`、`/accounts/data` 和店铺汇总时，`X-Desk-Today` 返回服务端北京日期。浏览器结合汇总的 `today` 使用最新已观察日期，避免旧请求跨午夜返回时回退。兼容总览从同一份已核摘要读取利润，发送前再次核对店铺绑定。缺少明确确认、核算状态冲突、存在缺口或仅有历史暂估时不得计入已确认小计。

`GET /accounts/overview?day=YYYY-MM-DD` 使用当前工作空间所有已绑定店铺。尚未确认首次扫码的记录不参与，已绑定但正在重登或重登失败的店仍列出状态和缺口。金额为整数分。`coverage.expected`、`coverage.available`、`coverage.complete` 分别表示预期店数、有效店数和是否完整。有可用结果时 `availableSubtotal` 单列可用小计，只有非空且覆盖完整时 `total` 才有值。没有可用店时两者都为 `null`，已核实的零仍是 0。该接口继续保留参考利润提示。

切换账号时通过同源存储事件通知工作台、团队页、店铺管理和单店旧页清除旧内容。浏览器禁止写入本地存储时尝试同源 BroadcastChannel，仅传递变更通知。恢复浏览器历史缓存时重新加载。前端清屏不替代服务端逐请求的工作空间、角色和店号检查。

现网站点沿用原配置。自建站迁移域名时，在项目根目录执行以下命令，生成独立预览目录。将示例域名替换为实际使用的 HTTPS 域名。

```sh
python3 -B -m deploy.site_origin https://merchant.example.org ./site-review
```

生成器不会安装配置。由管理员审阅 `site.conf` 中的域名、证书路径、绑定来源、服务端口及本机已有差异。核实证书、DNS 和已升级的两套健康检查程序，备份现有配置后，将 `pdd-dashboard-origin` 安装到 `/etc/`，对应服务的 `.service.d` 配置放到 `/etc/systemd/system/`，并同步 Nginx 站点。文件须由管理员拥有且普通用户不可写。在维护窗口校验 Nginx 配置，重载服务定义并重启受影响服务。检查登录、绑定窗口、非本站来源拒绝和本机 HTTPS 探测。回退时同步恢复这三处原件。来源必须精确匹配，不允许通配符、端口、尾斜杠或路径。
