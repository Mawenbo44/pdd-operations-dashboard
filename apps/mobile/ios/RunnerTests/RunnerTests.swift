import Foundation
import Testing

struct RunnerTests {
  @Test func pilotApplication() {
    #expect(Bundle.main.bundleIdentifier == "cn.aitianhui.dianzhangMobile.pilot")
    #expect(Bundle.main.object(forInfoDictionaryKey: "CFBundleName") as? String == "店账")
    #expect(Bundle.main.object(forInfoDictionaryKey: "NSAppTransportSecurity") == nil)
  }
}
