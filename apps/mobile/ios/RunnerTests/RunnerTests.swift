import Flutter
import Testing
import UIKit

struct RunnerTests {

  @Test func pilotConfiguration() {
    let app = Bundle.main
    #expect(app.bundleIdentifier == "cn.aitianhui.dianzhangMobile.pilot")
    #expect(app.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String == "店账 · 测试")
    #expect(app.object(forInfoDictionaryKey: "NSAppTransportSecurity") == nil)
    #expect(app.object(forInfoDictionaryKey: "UILaunchStoryboardName") as? String == "LaunchScreen")
  }

}
