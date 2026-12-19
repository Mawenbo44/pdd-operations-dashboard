# 移动端验收

## 离线联调

从 `apps/mobile` 运行。需要 Flutter、Dart、Node.js 和项目 Web 测试使用的 Python 环境。

```sh
flutter pub get
flutter analyze --no-pub
flutter test --no-pub
python -B -X utf8 tool/check_web.py
```

Python 在回环地址启动临时测试站，创建两个独立商家，A 有三家店和店主、操作员、只读成员，B 有一家与 A 同名的店。测试通过现有登录、成员与工作台处理代码，使用合成报表。测试用反向代理逻辑只转发当前登录成员的角色和工作空间。四个账号逐个退出，并核对清理状态。只读成员的问答只返回状态和可用的依据，测试不向外发出在线请求。

`web_reference.cjs` 仅在本机合成联调时执行。它读取当前仓库的 Web 汇总和首页排序函数，与 Dart 的两期金额、三条优先判断逐一比对。两端共用服务端的单日经营数据和业务公式。样本中 A 的每个角色核对 3 家 × 2 期 × 3 个金额，另加 3 项本期多店合计，B 的店主核对 6 项，合计 69 项。

## 真实测试站核对

只允许当前操作人使用其获准测试的账号。真实登录不在 CI 中运行，不接受命令行参数传入密码。只读工具复用移动端的 `DeskConnection`、`DecisionApi` 和 `Report`，目的地址固定为 `https://pdd.aitianhui.cn`。它不会复用浏览器会话。账号、密码都不回显。

```sh
dart tool/verify_site.dart
```

Windows 可在本目录执行 `dart compile exe tool/verify_site.dart -o Dianzhang-review.exe`，然后直接启动。此文件名下会在程序旁生成本轮脱敏的 `review-result.txt`，下一次运行前如需保留此前摘要，请先另存。禁止提交二进制和联调记录。

1. 选商家分组和预期角色，再登录。店主、操作员、只读成员分别使用各自账号。同一商家的不同成员用相同分组，第二个商家换另一个分组。组别只用于本地比较，不会发给服务端。
2. 核对 `/me` 角色、`/accounts/data` 登记集合。同一商家的不同角色应具有相同可见店铺。不同商家的登记 ID 集合应无交集。同名店铺不视作同一登记。仅店主读取自己的成员目录以验证正常入口。移动端不发起写操作权限试验。此验证不能证明所有后端写操作都已拒绝。
3. 取北京时间截止昨日的七天及相邻上期。按店逐个读取网页端 `/shop/{id}/desk/summary`，对照 `/desk/v1/decisions`。按整数分核对经营利润、订单实收、支付金额。订单实收按成交日计算，支付金额按支付日计算。站点配置、角色、账号和采集计划不做调整。不会调用同步、问答和导出接口。
4. 有采集进行时暂缓整轮，不同更新时间或缺报暂缓相关比较。决策端没有已确认金额时列为待核，即使网页端有预估值也不替换。发现差异需先核对两端时间和覆盖状态，禁止直接修改账本。
5. 每一轮都独立退出，下一次输入商家分组时按回车结束。真实验证的证据应另记录账号角色覆盖、日期范围、差异或缺失情况。工具无法代替实体设备和生产网络验证。

## iOS

应用标识为 `cn.aitianhui.dianzhangMobile.pilot`。Xcode 工程配置支持 iOS 15 及以上的 iPhone、iPad。使用项目锁定的 Flutter 版本和 Xcode 打开 `ios/Runner.xcworkspace`。启动页及图标与 Android 测试包同源。应用切到后台时遮挡店铺数据。

在 macOS 使用 `flutter build ios --simulator --debug` 构建模拟器应用，使用 `flutter build ios --release --no-codesign` 检查真机架构编译。GitHub 工作流 `mobile-ios.yml` 只保存模拟器应用、未签名设备包和未输入账号的启动截图。模拟器解压后在已启动的模拟器执行 `xcrun simctl install booted Runner.app` 和 `xcrun simctl launch booted cn.aitianhui.dianzhangMobile.pilot`。

真机安装与 TestFlight 分发需要对应开发团队、注册包名和签名。签名材料不得进入仓库或构建产物。未经签名的设备构建不能直接安装到 iPhone。
