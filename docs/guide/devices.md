# 在真机上跑

[Android 自动化](android.md) 和 [iOS 自动化](ios.md) 讲的写法、证据、归因，在真机上都一样；这一篇只讲真机和模拟器不同的地方：设备上要打开什么、iOS 的签名、哪些证据在真机上取不到、多台设备怎么分、云真机，以及常见的报错。

先说清楚验证范围：本框架的 CI 只在 **Android 模拟器**（Linux runner）和 **iOS 模拟器**（macOS runner）上跑验收，**没有在真机上跑过**。下面关于真机的步骤，Android 部分按 adb 和 uiautomator2 的行为写，iOS 部分按本框架锁定的 XCUITest 驱动 13.1.1 的源码和它的[官方文档](https://appium.github.io/appium-xcuitest-driver/latest/)写；厂商系统、具体机型上的差异，以设备上的实际表现为准。

## Android 真机

### 连上设备

1. 手机上打开"开发者选项"（多数系统是在"关于手机"里连续点"版本号"），再打开 **USB 调试**。
2. 用数据线连上电脑，手机弹出"允许 USB 调试吗"时允许（可以勾选"一律允许这台计算机"）。
3. 电脑上看设备状态：

```shell
adb devices
# R5CT1234ABC	device         ← 可以用
# R5CT1234ABC	unauthorized   ← 手机上还没点允许
# R5CT1234ABC	offline        ← 拔插一次，或 adb kill-server 后重连
```

不装 Android SDK 也行：uiautomator2 依赖的 adbutils 自带 `adb`（[安装](android.md#安装)）。

只连了一台设备时，`android.serial` 不用写；连了多台，在配置里写 `serial`，或者设环境变量 `ANDROID_SERIAL`（配置里的优先）：

```yaml
android:
  serial: R5CT1234ABC      # adb devices 第一列
  package: com.example.shop
```

### 无线连接

Android 11 起，开发者选项里有"无线调试"：

```shell
adb pair 192.168.1.23:37011        # "使用配对码配对设备"里显示的地址和端口，再输入配对码
adb connect 192.168.1.23:41235     # "无线调试"页面上显示的地址和端口（和配对的端口不同）
adb devices                        # 序列号就是 192.168.1.23:41235
```

`serial` 写成 `192.168.1.23:41235` 即可。无线连接比数据线慢，截图、取控件树更容易超时；手机息屏或换了网络会断开，每次跑之前确认 `adb devices` 里它是 `device`。

### 厂商系统的额外开关

模拟器上不需要、真机上常见的几项（名字和位置因系统而异）：

- **允许模拟点击**：部分系统把"用 adb 注入点击和输入"单独做成一个开关，例如小米 MIUI / HyperOS 的"USB 调试（安全设置）"。不打开时能截图、能读控件树，但点击和输入没有反应。
- **允许 USB 安装**：用 `app_path` 让框架装 App 时，有的系统要单独允许"通过 USB 安装应用"，或者在手机上逐次确认。
- **锁屏和息屏**：跑之前解锁，并在开发者选项里打开"充电时保持屏幕常亮"之类的选项；屏幕关掉后，点击会落空，截图是黑的。

### App 内网页和手机 Chrome

- **App 的 WebView 要能被调试**。模拟器是 userdebug 系统，所有 WebView 都能调试；**真机是正式系统，只有 App 自己调用了 `WebView.setWebContentsDebuggingEnabled(true)` 的 WebView 才能接上**。通常只在调试包里打开它，所以测 App 内网页要用调试包。
- **chromedriver 的大版本要和手机上的 WebView（测网站时是 Chrome）一致**。真机的 WebView 随应用商店更新，版本会变，CI 上固定的那个版本不一定对得上：

```shell
adb shell dumpsys package com.google.android.webview | grep versionName   # App 内网页
adb shell dumpsys package com.android.chrome | grep versionName           # 手机 Chrome
```

  按版本到 [Chrome for Testing](https://googlechromelabs.github.io/chrome-for-testing/) 下载对应的 chromedriver（115 之前的版本在旧的 chromedriver 下载站）。版本对不上时，框架当场报错并说明，不会等满超时。部分国产系统用自己的 WebView 内核，包名不是 `com.google.android.webview`，以 `adb shell dumpsys webviewupdate` 里 "Current WebView package" 一行为准。

### 证据和归因

和模拟器一样：截图、控件树、logcat 里被测 App 的行和崩溃 / ANR 行都取得到，崩溃照样判为产品缺陷。logcat 按设备上的时间截取用例窗口，手机时间和电脑不一致不影响。

## iOS 真机

真机要一台装了 Xcode 的 Mac（Appium 服务和 XCUITest 驱动装在上面，见 [iOS 自动化](ios.md#安装)），用数据线连上 iPhone。

### 设备上的设置

| 设置 | 位置 | 为什么 |
|---|---|---|
| 信任这台电脑 | 第一次连上时手机弹窗 | 不信任，Xcode 和驱动都看不到设备 |
| 开发者模式（iOS 16 起） | 设置 → 隐私与安全性 → 开发者模式 | 不打开，测试包装不上 |
| 启用 UI 自动化 | 设置 → 开发者 → Enable UI Automation | WebDriverAgent 靠它操作界面 |
| 关掉"缩放" | 设置 → 辅助功能 → 缩放 | 开着时元素坐标会算错 |
| 网页检查器、远程自动化（测网页时） | 设置 → App → Safari → 高级 → Web Inspector、Remote Automation（iOS 18 之前是 设置 → Safari → 高级） | 不打开，App 内网页和 Safari 都切不进去 |

`xcrun xctrace list devices` 或 Xcode 的 Devices 窗口里看设备的 UDID，写进 `ios.udid`（或 `IOS_UDID`）。

### WebDriverAgent 要签名

XCUITest 驱动在建会话时用 xcodebuild 编译 WebDriverAgent，装到手机上运行。模拟器不需要签名，真机需要。按驱动文档的[自动配置](https://appium.github.io/appium-xcuitest-driver/latest/getting-started/provisioning-profile/auto-config/)，付费开发者账号最省事，把签名信息写在 `ios.capabilities` 里：

```yaml
ios:
  udid: 00008110-001A2B3C4D5E801E
  bundle_id: com.example.shop
  app_path: build/Shop.ipa            # 真机用为这台设备签过名的 .ipa
  capabilities:
    appium:xcodeOrgId: ABCDE12345       # 团队 ID（10 位），开发者网站 Membership 页面上
    appium:xcodeSigningId: Apple Development
    appium:updatedWDABundleId: com.example.wda   # 描述文件要覆盖 com.example.wda.xctrunner
    appium:allowProvisioningDeviceRegistration: true   # 需要先在 Xcode 的 Accounts 里登录开发者账号
    appium:wdaLaunchTimeout: 240000     # 第一次编译 WebDriverAgent 要几分钟
```

- `updatedWDABundleId`：驱动把 WebDriverAgent 的 bundle id 换成它，xcodebuild 再加上 `.xctrunner` 后缀，所以描述文件要覆盖 `<它>.xctrunner`（或通配）。
- 免费账号、或者没有通配描述文件的付费账号，要按驱动文档的[通用配置](https://appium.github.io/appium-xcuitest-driver/latest/getting-started/provisioning-profile/generic-device-config/)改 bundle id 或重签。
- 编译失败时（xcodebuild 退出码 65 多半是签名问题），加 `appium:showXcodeLog: true` 看 xcodebuild 的完整输出。
- 每次会话都编译很慢；iOS 17 起可以先装好 WebDriverAgent，用 `appium:usePreinstalledWDA` 直接启动，细节见驱动的[能力参考](https://appium.github.io/appium-xcuitest-driver/latest/reference/capabilities/)。

本框架一次测试会话只建一个 Appium 会话，WebDriverAgent 只在会话开始时编译、安装一次。

### iOS 18 起：先开隧道

驱动和 iOS 18 及以上的真机，推荐经"远程 XPC 隧道"通信（[驱动文档](https://appium.github.io/appium-xcuitest-driver/latest/guides/remotexpc-tunnels-real-devices/)）。在 Mac 上另开一个终端，跑测试期间一直开着：

```shell
sudo appium driver run xcuitest tunnel-creation     # 要 root：它要建虚拟网卡
appium driver doctor xcuitest                        # 检查环境
```

不开隧道时，驱动退回 usbmux：系统日志、装卸 App、Safari 和 App 内网页、经 xcodebuild 启动的 WebDriverAgent 照常能用，**但取不到崩溃报告**。iOS 17 及更早的设备不支持隧道，始终走 usbmux。

### 证据和归因在真机上的差别

| | 模拟器 | 真机：iOS 18 起，开着隧道 | 真机：iOS 18 起没开隧道，或 iOS 17 及更早 |
|---|---|---|---|
| 截图、元素树 | 有 | 有 | 有 |
| 设备日志（被测 App 的行和崩溃行） | 有 | 有 | 有 |
| 崩溃报告 | 有 | 有 | **没有** |
| "App 崩溃 → 产品缺陷"的归因 | 有 | 有 | **没有** |
| 查找落空的归因、网页的 HTML 和控制台 | 有 | 有 | 有 |

框架靠崩溃报告判"App 崩溃"。取不到崩溃报告时，App 崩了之后的失败（元素找不到、等待超时）会按查找落空的规则归因，通常是"待确认"；设备日志里的崩溃行照样留作证据，看报告时以它为准。所以在真机上要依赖崩溃归因，用 iOS 18 以上的设备并开着隧道。

### App 内网页和 Safari

- **App 的 WKWebView 要可检查**：iOS 16.4 起，App 要把 WKWebView 的 `isInspectable` 设为 `true`（[驱动文档](https://appium.github.io/appium-xcuitest-driver/latest/guides/hybrid/)），需要改 App 的代码，通常只在调试包里打开。做不到时，Mac 上 Safari 的"开发"菜单里也看不到这个网页，Appium 的上下文列表里同样没有它。
- 手机上的 Web Inspector 和 Remote Automation 两个开关见上面的表。
- 写法和模拟器上一样（[App 内的 H5 页面](ios.md#app-内的-h5-页面)、[Safari 里的网站](ios.md#safari-里的网站)）。

## 多台设备

框架让同一台设备一次只跑一条用例（资源锁 `device:<serial>` / `device:<udid>`）。一次运行只连一台设备：配置里的 `serial` / `udid` 对这次运行的所有 worker 都一样，所以对同一台设备开 `--workers` 不会更快，用例只是轮流排队。用多台设备有两种目的，做法不同。

**把一套用例分给几台设备，为了快**：每台设备单独跑一部分（按目录分），各出一份报告，最后合并成一份（合并的规则见 [接入 CI](ci.md#分片到多个-job)）。

```shell
# Android：环境相同，用 ANDROID_SERIAL 分设备（配置里不写 serial）
ANDROID_SERIAL=R5CT1234ABC ipandora run tests/app/login -d out/a --no-archive &
ANDROID_SERIAL=R5CT5678DEF ipandora run tests/app/cart  -d out/b --no-archive &
wait
ipandora merge out/a out/b -o merged
```

iOS 每台设备除了 UDID，还要不同的 `appium:wdaLocalPort`（同一台 Mac 上同时开着的会话各占一个本机端口），这只能写在配置里，所以每台设备一个环境文件，合并时加 `--allow-mixed-env`：

```yaml
# conf/iphone-a.yaml
ios:
  udid: 00008110-001A2B3C4D5E801E
  capabilities:
    appium:wdaLocalPort: 8100
```

```yaml
# conf/iphone-b.yaml
ios:
  udid: 00008120-0004A5B6C7D8E02F
  capabilities:
    appium:wdaLocalPort: 8101
```

```shell
ipandora run tests/app/login -e iphone-a -d out/a --no-archive &
ipandora run tests/app/cart  -e iphone-b -d out/b --no-archive &
wait
ipandora merge out/a out/b -o merged --allow-mixed-env
```

**同一套用例在几台设备上都跑一遍，为了看兼容性**：每台设备一份报告，分开看，**不要合并**。合并把同一条用例只计一次，几台设备的结论会被并成一个（一台失败、一台通过，合并后只剩"失败"和一条"分片之间结论不一致"），看不出是哪台设备的问题。

## 云真机

- **Android**：uiautomator2 要直接用 adb。提供远程 adb 的平台（`adb connect <地址>:<端口>`）可以用，`serial` 写那个地址；网络延迟会让每步都变慢。
- **iOS**：`ios.server` 指向平台给的 Appium 地址，平台要求的能力写在 `ios.capabilities` 里。框架的证据来自 Appium 的 `syslog`、`crashlog`、`safariConsole` 三个日志，平台不开放的那几项就取不到，相应的归因也就没有（见上面的表）；截图和元素树一般都有。

这两条都没有在本框架的 CI 上验证过。

## 常见问题

| 现象 | 原因和办法 |
|---|---|
| `adb devices` 里是 `unauthorized` | 手机上没允许 USB 调试；在手机上点允许，必要时开发者选项里"撤销 USB 调试授权"后重连 |
| 连了多台设备，报错说有不止一台设备 | 在配置里写 `android.serial`，或设 `ANDROID_SERIAL` |
| Android 上截图、读控件树都正常，点击没反应 | 厂商系统的"允许模拟点击"类开关没开（见上文） |
| `android_webview()` 等满超时也接不上 | 真机上 App 没调用 `setWebContentsDebuggingEnabled(true)`，或 App 的 WebView 在另一个进程（`android_webview(process='包名:进程名')`） |
| chromedriver 当场报版本不符 | 手机上的 WebView / Chrome 更新了，按新版本换 chromedriver |
| iOS 建会话时 xcodebuild 失败（退出码 65） | WebDriverAgent 签名问题：检查 `xcodeOrgId`、描述文件是否覆盖 `<updatedWDABundleId>.xctrunner`，加 `appium:showXcodeLog: true` 看详细输出 |
| iOS 建会话超时 | 第一次编译 WebDriverAgent 要几分钟，加大 `appium:wdaLaunchTimeout`；手机要解锁 |
| iOS 上切不进网页，上下文列表里只有 `NATIVE_APP` | 手机上 Web Inspector 没开，或 App 的 WKWebView 没设 `isInspectable` |
| iOS 真机上 App 明明崩了，归因却是"待确认" | 取不到崩溃报告：iOS 17 及更早，或 iOS 18 起没开隧道（见上文）；看报告里设备日志的崩溃行 |
