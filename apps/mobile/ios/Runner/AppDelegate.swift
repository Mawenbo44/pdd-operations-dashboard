import Flutter
import UIKit

@main
@objc class AppDelegate: FlutterAppDelegate, FlutterImplicitEngineDelegate {
  private let covers = NSMapTable<UIWindow, UIView>.weakToWeakObjects()

  override func application(
    _ application: UIApplication,
    didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
  ) -> Bool {
    let center = NotificationCenter.default
    center.addObserver(self, selector: #selector(coverReports(_:)),
                       name: UIScene.willDeactivateNotification, object: nil)
    center.addObserver(self, selector: #selector(revealReports(_:)),
                       name: UIScene.didActivateNotification, object: nil)
    return super.application(application, didFinishLaunchingWithOptions: launchOptions)
  }

  // Keep shop details and the member form out of the app switcher snapshot.
  @objc private func coverReports(_ notification: Notification) {
    guard let scene = notification.object as? UIWindowScene else { return }
    for window in scene.windows where window.rootViewController is FlutterViewController {
      guard covers.object(forKey: window) == nil else { continue }
      let cover = UIView(frame: window.bounds)
      cover.backgroundColor = UIColor(red: 16/255, green: 86/255, blue: 79/255, alpha: 1)
      cover.autoresizingMask = [.flexibleWidth, .flexibleHeight]
      window.addSubview(cover)
      covers.setObject(cover, forKey: window)
    }
  }

  @objc private func revealReports(_ notification: Notification) {
    guard let scene = notification.object as? UIWindowScene else { return }
    for window in scene.windows {
      covers.object(forKey: window)?.removeFromSuperview()
      covers.removeObject(forKey: window)
    }
  }

  func didInitializeImplicitFlutterEngine(_ engineBridge: FlutterImplicitEngineBridge) {
    GeneratedPluginRegistrant.register(with: engineBridge.pluginRegistry)
  }
}
