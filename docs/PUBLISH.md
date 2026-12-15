# 单商品发布与审核

商品制作和审批演练默认只在本店工作台完成。演练不会在拼多多创建草稿。正式发布仅支持国内普通新品、单规格、非预售。店主需要先完成拼多多开放平台授权，再核实模板和本次提交内容。已有商家后台登录、采集权限、AI 密钥均不能代替发品授权。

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

## 预览和审核

- `status` 和 `preview` 只做本地检查。未授权也能保存草稿。预览按整数分重新计算成本和单笔利润，阻断费用缺项、试算亏损、商品信息不全等情况。单买价须高于拼团价。商家优惠影响利润试算，不会自动创建活动或降低发品时的拼团标价。实际发布库存为可售件数除以每单件数后向下取整。
- `check` 只读。它核对令牌实际所属店铺、逐级可发布类目、规则摘要、必要属性、售后政策与新商品运费模板。不可确认的规则仍须复核，不会因平台空响应而自动通过。
- `submit` 仅供服务端在店主确认、审批仍有效且已持久记录防重标识后调用。指纹绑定店铺号和实际发品请求。正式请求会将单一 SKU 设置为可售，审核通过后可能直接上架。程序只调用一次商品新增接口，不自动重试。只有同时返回商品号和提交号才记为「已受理」。网络超时或回执缺失时保留「待核」，先在商家后台查商品和提交记录。
- `review` 按本店已保存的提交号回读审核记录。编辑中、审核中、通过、驳回分别显示，驳回时显示平台说明。记录不唯一、跨店、状态未知或未能取得回执时保持待核。审核通过仍需到商品列表确认实际在售状态。

## 接口依据与验证范围

接入时以[拼多多开放平台](https://open.pinduoduo.com/application/document/api?id=pdd.goods.add)对当前应用开放的文档与授权为准。适配使用公开 SDK 的[签名实现](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/core/src/libs/pdd-client.ts)、[店铺身份](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/dianPu/PddMallInfoGet.ts)、[可发布类目](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/shangPin/PddGoodsAuthorizationCats.ts)、[类目规则](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/shangPin/PddGoodsCatRuleGet.ts)及[物流模板](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/shangPin/PddGoodsLogisticsTemplateGet.ts)字段。

[商品新增字段及回执](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/shangPin/PddGoodsAdd.ts)与[另一份公开请求模型](https://docs.rs/pdd/latest/src/pdd/requests/pdd_goods_add.rs.html)交叉核对。[审核状态及驳回说明](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/shangPin/PddGoodsCommitStatusGet.ts)与[审核状态枚举](https://github.com/lywzx/pdd-node-sdk/blob/master/packages/pdd-origin-api/src/shangPin/PddGoodsCommitListGet.ts)来自同一 SDK。以上公开模型无法证明任何特定商家已取得发品权限。

离线测试运行 `python -B -X utf8 -m unittest discover -s tests -p test_ops_publish.py -v`。测试使用临时目录、合成模板和被替换的 HTTP 连接。未验证真实店铺的 API 权限、类目适配、正式发布或真实审核结果。
