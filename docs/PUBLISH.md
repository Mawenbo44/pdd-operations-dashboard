# 单商品发布与审核

商品制作和审批演练默认只在本店工作台完成。演练不会在拼多多创建草稿。正式发布适配国内普通非预售新品，一个链接可包含一个或多个已核实的规格。每个 SKU 对应一个平台规格编号。店主需要先完成拼多多开放平台授权，再核实模板和本次提交内容。已有商家后台登录、采集权限、AI 密钥均不能代替发品授权。

## 逐店配置

1. 店主在拼多多开放平台为应用授权。由服务管理员核对应用的店铺信息、可发布类目、发布规则、物流模板、商品新增和审核查询权限。当前工作台不接收密钥，也不自动续期。
2. 在服务器受限目录中为每个真实平台店铺号单独准备一个 JSON 文件。只允许服务管理员读取源文件。通过承载工作台的 systemd 服务注入，例如 `LoadCredential=pdd-publish-820100.json:/etc/pdd/private/pdd-publish-820100.json`。服务读取 `$CREDENTIALS_DIRECTORY/pdd-publish-<平台店铺号>.json`。该编号由后端根据当前空间和已登记店铺获得。切勿将源文件放进仓库、店铺报表、部署包或日志。
3. 先启用只读核验，令 `enabled=true`、`allowSubmit=false`、`approved=false`。按下表准备对应实物的模板。修改凭据后让 systemd 重新装载服务配置并重启对应服务。创建同款工作台草稿，店主点击「核验平台权限」。从检查结果 `report.ruleDigest` 取得当前规则摘要，同时在开放平台核对完整规则、属性、售后承诺和资质。摘要本身不能证明模板正确。
4. 核对无误后由管理员将对应模板标记为 `approved=true`，写入已审核的 `ruleDigest`。只有店主允许正式提交时才将此店的 `allowSubmit` 改为 `true` 并重新装载凭据。重新核验并逐项检查本次发布预览。每次正式确认仍会复查店铺、类目和运费模板。核验成功不代表平台一定接受该商品。
5. 暂停新增时将 `allowSubmit` 设为 `false`，可保留查审功能。撤销全部访问时关闭 `enabled`、移除凭据并在平台撤销授权。关闭本地功能不会撤回已提交的商品。

以下是不可用的合成配置。空值、示例编号和时间都需要按授权结果与已核实实物替换。

```json
{
  "mallId": "820100",
  "enabled": false,
  "allowSubmit": false,
  "allowImageUpload": false,
  "clientId": "",
  "clientSecret": "",
  "accessToken": "",
  "expiresAt": 0,
  "templates": [{
    "approved": false,
    "ruleDigest": "",
    "categoryPath": [10, 20, 30],
    "templateId": "60",
    "specId": "101",
    "match": {
      "name": "合成测试杯",
      "category": "玻璃杯",
      "brand": "合成样品",
      "origin": "测试产地",
      "materials": "玻璃",
      "sku": "透明两件组",
      "units": 2
    },
    "marketPrice": 1700,
    "weight": 500,
    "shipmentLimitSecond": 86400,
    "isRefundable": true,
    "isFolt": false,
    "detailGallery": [],
    "goodsProperties": [],
    "skuProperties": []
  }]
}
```

| 字段 | 取值及核验方式 |
| --- | --- |
| `mallId`、`clientId`、`clientSecret`、`accessToken`、`expiresAt` | 平台店铺号、应用标识与密钥、该店授权令牌和失效时刻。失效时刻为 Unix 秒整数。过期、店铺不符或缺项即停用 |
| `categoryPath`、`templateId`、`specId` | 三级或四级的完整可发布类目路径，不含根节点 0。末项为叶子类目。另两项为本店新商品运费模板 ID 与单一规格 ID。编号建议用十进制字符串保存 |
| `match` | 品名、正式叶子类目名称、品牌、产地、材料、销售规格和每单件数必须与该草稿逐一匹配。未填产地或材料的模板也要明确写空字符串。重复匹配会阻止提交 |
| `ruleDigest` | 将平台 `cat_rule_get_response` 去掉顶层 `request_id`，按键排序，紧凑 JSON，保留原始中文，UTF-8 编码后取 SHA-256 小写十六进制。平台有变动时重新核对模板 |
| `marketPrice`、`weight` | 有依据的商品参考价，单位分。单个销售规格的重量，单位克。参考价应不低于单买价 |
| `shipmentLimitSecond`、`isRefundable`、`isFolt` | 发货承诺秒数 86400 或 172800，是否支持七天无理由退换、是否作出假一赔十承诺。均由商家明确确认 |
| `detailGallery` | 提前通过本店平台图片空间上传并核实的 1 至 20 张详情图。首图由该草稿独立传入，用于轮播首图及 SKU 缩略图。只接收允许的平台 HTTPS 域名且不带查询参数。系统不下载图片，权属、尺寸与内容由店主核实 |
| `goodsProperties`、`skuProperties` | 按平台规则提供商品属性与 SKU 属性数组。仅在确实没有相应属性时传空数组。每项须有 `ref_pid` 和有效的 `vid` 或 `value`，销售属性的 `spec_id` 须与规格一致。需要特殊标品、必设多件优惠或当前模板无法解释的强制规则时请使用官方后台 |

## 多规格共用一个链接

每个可售 SKU 使用一份独立模板，每份复用上表字段。为属于同一个商品链接的模板增加相同的非空 `listingGroup`，例如 `cup-series`。请逐项确认各模板的 SKU 名、每单件数、重量、规格编号、规格缩略图和属性值。旧模板不加分组仍可发布单一规格。单个商品本地至多接收 50 个 SKU，实际限制以该店类目为准。

| 字段 | 处理方式 |
| --- | --- |
| `match` | 逐项精确匹配品名、规格名和每单件数。缺失的品牌、类目、产地、材质仅由唯一且已批准的本店实物模板补全。多个候选或与商家填写内容冲突时不填 |
| `listingGroup` | 组内共用商品名称、类目路径、品牌、产地、材质、运费模板、规则摘要、参考价、发货及售后承诺。分组不适用于不同产品拼接 |
| `goodsProperties` | 各模板非销售属性必须一致。销售属性含本规格的 `spec_id`，对应同一销售属性维度，汇总后只提交一份商品属性数组。在线核对每个 SKU 与各自的选项 |
| `skuProperties`、`weight` | 每个 SKU 独立使用其对应模板的规格属性和实际克重 |
| `carouselGallery`、`detailGallery` | 草稿可选用已上传的本店图集。无草稿图集时可从已匹配的主推规格模板带入。轮播首张必须与首图相同，轮播最多 10 张，详情最多 20 张，每组内部不重复 |
| `thumbUrl` | 每个模板可提供对应的官方规格图地址。优先使用已确认的草稿规格图，没有独立缩略图时沿用主图 |

服务层 `autofill(mid, product, image)` 返回商品及主图，不联网。多规格商品的 `product.variants` 包含主推款和其余 SKU，首行与顶层主推信息保持一致。每行使用 `input`、`singlePrice`、`groupPrice`，可选 `specId`、`image`。按规格分别重算成本、库存和可售整单数。同一批原料若用于多个规格，商家需先拆分库存配额，不能让每个 SKU 都占用同一份原料。标题使用共用实物字段，详情列出所有可选规格。

## 图片空间上传

默认不上传。图片上传需要该店应用获得图片空间权限，且店铺配置的 `allowImageUpload` 为布尔值 `true`。该开关独立于 `allowSubmit`。关闭发品时如果也需暂停图片上传，请同时关闭这两个开关。权限状态 `uploadEnabled` 表示本地配置有效，实际授权仍需平台核实。

每次店主明确确认后由服务层调用 `upload_image(mid, jpeg)`。只接受画布导出的 JPEG 字节，单张最多 1 MiB，宽 480 至 1200 像素，高不超过 1500 像素。带 EXIF 的相机原图应先通过画布导出。不接受文件路径、任意外部地址或第三方上传代理。提交前检查本次令牌的实际平台店铺号，独立调用一次图片空间接口。只有取得有效文件编号和无查询串的平台 HTTPS 地址后才返回图片地址。超时或不完整回执请先核对该店图片空间，避免重复上传。

## 预览和审核

单店可同时保留 300 份活动草稿。待核对、检查受阻、驳回待改和待审批占用名额。撤销、完成演练或已发送至平台的记录释放名额。演练后重新核验或申请时再次检查上限。正式提交回执和指纹继续保留，撤销其他草稿不会放开重复发送。

- `status` 和 `preview` 只做本地检查。未授权也能保存草稿。预览按整数分重新计算成本和单笔利润，阻断费用缺项、试算亏损、商品信息不全等情况。单买价须高于拼团价。商家优惠影响利润试算，不会自动创建活动或降低发品时的拼团标价。实际发布库存为可售件数除以每单件数后向下取整。
- `check` 只读。它核对令牌实际所属店铺、逐级可发布类目、规则摘要、必要属性、售后政策与新商品运费模板。不可确认的规则仍须复核，不会因平台空响应而自动通过。
- 多规格预览在 `summary.variants` 中按规格展示平台编号、价格、可售整单数、属性、图片和阻断原因。费用、价格或库存缺失时可在本店演练，不允许正式提交。任意一个 SKU 不通过时整批阻止，不单发其余规格。
- `submit` 仅供服务端在店主确认、审批仍有效且已持久记录防重标识后调用。指纹绑定店铺号和完整发品请求，包括各 SKU 的价格、库存、图片及属性。正式请求会将所有指定 SKU 设置为可售，审核通过后可能直接上架。一个链接的全部 SKU 只调用一次商品新增接口，不自动重试。只有同时返回商品号和提交号才记为「已受理」。网络超时或回执缺失时保留「待核」，先在商家后台查商品和提交记录。
- `review` 按本店已保存的提交号回读审核记录。编辑中、审核中、通过、驳回分别显示，驳回时显示平台说明。记录不唯一、跨店、状态未知或未能取得回执时保持待核。审核通过仍需到商品列表确认实际在售状态。

## 错误回执与旧记录

发品请求发出前，本地资料不全或只读身份、类目和物流核验失败可修正后重试。请求发出后，平台仅返回数字错误码无法证明商品未创建。此时与超时、回执缺项一样，按 `uncertain` 保留指纹，拦截同一草稿及相同内容副本的再次提交。未按错误码推定可安全重试。请在相应店铺后台按提交时间、商品与规格核对，不要用修改资料的方式重复提交。

读取旧记录时，若 `submission.state=blocked`、`submission.online=true` 且保有指纹，即使旧版本清掉了 `sent`，也按待核保护。这项兼容处理不会重写原操作流水。旧回执被覆盖、从过早备份恢复等情况仍需人工对照平台记录。

## 接口依据与验证范围

接入时以[拼多多开放平台](https://open.pinduoduo.com/application/document/api?id=pdd.goods.add)对当前应用开放的文档与授权为准。适配使用公开 SDK 的[签名实现](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/core/src/libs/pdd-client.ts)、[店铺身份](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/dianPu/PddMallInfoGet.ts)、[可发布类目](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/shangPin/PddGoodsAuthorizationCats.ts)、[类目规则](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/shangPin/PddGoodsCatRuleGet.ts)及[物流模板](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/shangPin/PddGoodsLogisticsTemplateGet.ts)字段。

[商品新增字段及回执](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/shangPin/PddGoodsAdd.ts)与[另一份公开请求模型](https://docs.rs/pdd/latest/src/pdd/requests/pdd_goods_add.rs.html)交叉核对。[审核状态及驳回说明](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/shangPin/PddGoodsCommitStatusGet.ts)与[审核状态枚举](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/shangPin/PddGoodsCommitListGet.ts)来自同一 SDK。以上公开模型无法证明任何特定商家已取得发品权限。

图片空间上传参数及响应参考 [商品图片空间 SDK 类型](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/shangPin/PddGoodsFilespaceImageUpload.ts)，上传网关及签名参考 [PHP 客户端](https://github.com/justmd5/pinduoduo-sdk/blob/master/src/Api.php) 和 [图片文件签名说明](https://packagist.org/packages/pdd-sdk/pdd-sdk)。启用前请依据[该店开放平台应用文档](https://open.pinduoduo.com/application/document/api?id=pdd.goods.filespace.image.upload)核实字段与当前权限。

离线测试运行 `python -B -X utf8 -m unittest discover -s tests -p test_ops_publish.py -v`。测试使用临时目录、合成模板和被替换的 HTTP 连接。未验证真实店铺的 API 权限、类目适配、图片上传、正式发布或真实审核结果。
