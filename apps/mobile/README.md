# 店账移动端 Android 与 iOS 内测

此目录独立构建 Flutter 应用。两端共用登录、筛选、决策和问答代码。现有业务程序、采集进程和迁移脚本都不依赖移动端。

| 目标 | 最低版本 | 内测应用 ID | 分发 |
| --- | --- | --- | --- |
| Android | API 24 | `cn.aitianhui.dianzhang_mobile.pilot` | 测试签名 APK |
| iPhone、iPad | iOS 15 | `cn.aitianhui.dianzhangMobile.pilot` | 模拟器构建免签。真机和 TestFlight 需 Apple 签名 |

## 验收顺序

1. 打开「店账 · 测试」，点「体验演示数据」。离线样例默认展示两家店，近 7 天利润为 ¥8,426.50，较上期增加 ¥830.00。
2. 打开「全部 17 项」，搜索「库存」，查看可售 12 件的判断和复核方法。点「就这项提问」，确认问题后发送，查看「本地分析」与「回答依据」。演示模式只使用内置合成数据。
3. 点筛选按钮，选中全部三家店。第三家存在缺报，合计应显示待核。切换范围会清空上次问答，日期按北京时间计算。
4. 退出演示，用测试站已授权的成员账号登录。比对 [Web 经营决策](https://pdd.aitianhui.cn/desk?page=decisions) 上的角色、同一批已就绪店铺、相同日期和经营利润。切换至另一商家账号时，之前的店铺与问答均不应出现。没有就绪店铺时应显示提示。
5. 真实登录后打开「问答」，检查标准与深度的当前可用状态。页面加载只读取能力状态。点击问题或发送会请求服务器，可能产生在线模型费用。用演示模式验证免费流程。线上模型不可用时，以服务器实际返回的「本地分析」和原因说明为准。

## 接口边界

移动端使用测试站 `https://pdd.aitianhui.cn` 的现有同源接口。登录与问答沿用服务端的权限判断。App 不提供邀请、改权、写成本、采集、补采或自动提问功能。独立 FastAPI 的接口与认证方式见 [API 文档](../../docs/API.md)，两套会话分别管理，客户端不携带独立试点令牌。

| 请求 | 用途 |
| --- | --- |
| `POST /login`、`POST /logout` | 成员表单登录与退出。会话仅在进程内使用，退出后清除。断网退出时服务器端会话可能保留至过期。 |
| `GET /me`、`GET /accounts/data` | 由服务器确定工作空间和角色，客户端仅选择当前账号的就绪店铺。 |
| `GET /desk/v1/decisions` | 以重复的 `shop` 参数传内部登记 ID，日期为 `from`、`to`。用整数分汇总服务器金额，缺项不补零。含 1 项跨店比较、每店 16 项基础判断，以及服务端提供的可选扩展判断。 |
| `GET /desk/v1/assistant` | 登录后、切换范围或刷新时读取标准与深度模式状态。 |
| `POST /desk/v1/assistant` | 按用户操作发送问题、模式和店铺日期范围。追问时附上上一问及服务端返回的 `context`（若有），切换范围即清空。携带 `X-Dashboard: sync`，按实际 `provider` 标记来源。密钥仅在服务器配置。 |
| `POST /desk/v1/action` | 档案、对标、计划和复盘均提交当前店铺标识与版本，由服务端复核权限。保存期间收到会话失效通知会退出工作空间。 |

移动端只展示已有计算结果。对业务规则的修改应先在 Python 服务层及其测试完成，再更新 Dart 的契约测试。演示数据不参与在线计算。服务端拒绝会话或店铺权限时返回登录页。

## 构建与测试

本次使用 Flutter 3.50.3、Dart 3.14.3、JDK 21、Android SDK 36、NDK 28.2.13676358、CMake 3.22.1、Gradle 9.5.0。在本目录运行以下命令。使用国内 Flutter 镜像的环境可将 `PUB_HOSTED_URL` 设为 `https://pub.flutter-io.cn`。

```sh
flutter pub get
flutter analyze --no-pub
flutter test --no-pub
python -B -X utf8 tool/check_web.py
flutter build apk --release
```

`tool/check_web.py` 需要仓库 Web 测试所用的 Python 环境和 PATH 上的 Dart、Node.js。它在回环地址随机端口启动临时服务，以合成店主、操作员和只读成员调用登录和工作台处理代码。三店商家运行扩展分析，同名店铺所在的另一商家保留基础结构。脚本检查店铺范围、两期金额、首屏判断、回答依据及退出，每家店对照 6 项金额，多店另比 3 项本期合计。单列缺少的基础场景编号，扩展卡数量不影响金额核对。测试使用临时数据库、合成采集结果，禁用模型调用。外部 HTTPS 代理、手机输入法和真实模型服务需单独验收。

通用 APK 位于 `build/app/outputs/flutter-apk/app-release.apk`。本机 SDK 路径、构建缓存、签名文件和安装包不入库。

### iOS 验证与分发

1. 任意开发机上运行 `python3 tool/check_ios.py` 核对项目标识、启动页和图标。`flutter test` 含 iPhone 横竖屏和 iPad 的布局与键盘测试。两项检查均无法代替 Xcode 编译。GitHub Actions 的 [iOS pilot](../../.github/workflows/mobile-ios.yml) 任务支持手动触发编译。测试包和空白登录截图默认保存七天。
2. 在已装 Xcode 和 iPhone 模拟器的 Mac 上运行 `bash tool/test_ios.sh`。脚本按锁文件安装依赖，创建临时模拟器，安装并启动应用，保留登录截图及模拟器包到 `build/ios-check/`，然后编译无签名 Release。脚本退出时删除它创建的模拟器。锁文件的包源为国内镜像。切换包源时只调整源地址，保留版本与校验值。
3. 真机调试在 Xcode 打开 `ios/Runner.xcworkspace`，为 Runner 选择有权使用应用 ID 的团队和目标设备。核对键盘、系统返回手势、后台切回、弱网、登录过期与退出后清空。使用新版本号打包前核对隐私披露和服务端地址。
4. 获得分发授权后，按 [Flutter iOS 发布说明](https://docs.flutter.dev/deployment/ios) 在 Mac 上执行 `flutter build ipa --release` 并验证归档，在 App Store Connect 选择对应的内测组。不要上传证书、私钥、描述文件或 Apple 登录资料到仓库。模拟器包和未签名构建无法直接装到 iPhone。
