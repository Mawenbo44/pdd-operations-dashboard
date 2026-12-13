"""Validate checked-in iOS metadata and icons without requiring Xcode."""
import json
from pathlib import Path
import plistlib
import struct
from xml.etree import ElementTree

ios = Path(__file__).resolve().parents[1] / 'ios'
runner = ios / 'Runner'
project = (ios / 'Runner.xcodeproj/project.pbxproj').read_text(encoding='utf-8')
assert project.count('PRODUCT_BUNDLE_IDENTIFIER = cn.aitianhui.dianzhangMobile.pilot;') == 3
assert project.count('IPHONEOS_DEPLOYMENT_TARGET = 15.0;') == 3
assert project.count('TARGETED_DEVICE_FAMILY = "1,2";') == 3
assert 'DEVELOPMENT_TEAM =' not in project
info = plistlib.loads((runner / 'Info.plist').read_bytes())
assert info['CFBundleName'] == '店账'
assert info['CFBundleIdentifier'] == '$(PRODUCT_BUNDLE_IDENTIFIER)'
assert info['CFBundleVersion'] == '$(FLUTTER_BUILD_NUMBER)'
assert 'NSAppTransportSecurity' not in info
for storyboard in ('UILaunchStoryboardName', 'UIMainStoryboardFile'):
    ElementTree.parse(runner / 'Base.lproj' / (info[storyboard] + '.storyboard'))

for folder in ('AppIcon.appiconset', 'LaunchImage.imageset'):
    assets = runner / 'Assets.xcassets' / folder
    images = json.loads((assets / 'Contents.json').read_text(encoding='utf-8'))['images']
    assert images
    for image in images:
        size = int(float(image.get('size', '108x108').split('x')[0]) * int(image['scale'][0]))
        png = (assets / image['filename']).read_bytes()
        assert png[:8] == bytes.fromhex('89504e470d0a1a0a')
        assert struct.unpack('>IIBB', png[16:26]) == (size, size, 8, 2), image
    print(f'{folder}: {len(images)} opaque RGB entries validated')
