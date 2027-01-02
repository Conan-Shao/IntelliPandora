# Android 自动化

用 [uiautomator2](https://github.com/openatx/uiautomator2) 测 Android App：用例拿到的就是它的 `Device`，写法照它自己的文档；框架负责 App 的生命周期、同一台设备一次只给一条用例、失败时的证据，以及失败归因。设计依据见 [决策记录 14](../design/decisions/14-技术方案与实施计划.md) §5。

## 安装

```shell
pip install 'intellipandora[android]'
```

uiautomator2 带来 adbutils，adbutils 的 wheel 里自带 `adb`；也会用 PATH 里的 adb。设备可以是真机（打开 USB 调试，见 [在真机上跑](devices.md#android-真机)），也可以是模拟器。第一次连接时，uiautomator2 会把它自带的设备端服务（`u2.jar`，3.9 起是 `u2.apk`）推到设备上运行。

## 配置

在环境的 `conf/<env>.yaml`（或项目的 `conf/config.yaml`）里：

```yaml
android:
  serial: emulator-5554          # 不写：用 $ANDROID_SERIAL；都没有：连着的那一台
  package: com.example.shop      # 被测 App 的包名（测手机 Chrome 里的网站时换成 browser: Chrome，见下文）
  app_path: build/shop.apk       # 可选：每次会话开始时装一次，相对项目根目录
  clear_data: false              # true：每条用例前 pm clear，从干净的数据开始
  keep_app: false                # true：用例结束后不停 App
  chromedriver: tools/chromedriver  # 可选：测 App 内的 H5 时用，版本要和设备上的 WebView 对上（见下文）
```

## 写用例

```python
def test_login(android):
    android(text='登录').click()
    android(resourceId='com.example.shop:id/user').set_text('alice')
    assert android(text='欢迎').exists
```

- `android` 是 `uiautomator2.Device`。每条用例开始前 App 已经启动（`clear_data` 时先清数据），结束后停掉。
- 需要会话范围的设备（比如在 fixture 里先登录一次），用 `android_device`：它不启动、不停止 App，也不加锁。
- `android(...)`、`android.xpath(...)`、`android.swipe(...)` 等都是 uiautomator2 自己的接口，框架不包一层。
- fixture 叫 `android` 而不是 `device`：pytest-playwright 已经有一个叫 `device` 的 fixture（浏览器的设备模拟），同名会让 Web 用例全部出错。

## App 内的 H5 页面

uiautomator2 看得到 WebView 里显示的文字，按文字点击照常能用；要用 CSS 选择器、看页面 HTML 和 JavaScript 控制台，就切进网页。`android_webview` 给出一个函数，调用时用 chromedriver 接上正在运行的 App 里的 WebView，返回 Selenium 自己的 WebDriver：

```python
from selenium.webdriver.common.by import By


def test_pay_in_the_cart_page(android, android_webview):
    android(text='购物车').click()                     # 原生界面：uiautomator2
    web = android_webview()                            # 等 WebView 出现，最多 30 秒
    web.find_element(By.CSS_SELECTOR, '[data-testid="pay"]').click()
    assert android(text='支付成功').wait(timeout=10)   # 回到原生界面，照常用 android
```

- **chromedriver 要自己准备**，写在 `android.chromedriver`（或环境变量 `CHROMEDRIVER`），相对路径从项目根目录算。它的大版本要和设备上 WebView 的大版本一致：`adb shell dumpsys package com.google.android.webview | grep versionName` 看 WebView 版本，到 [Chrome for Testing](https://googlechromelabs.github.io/chrome-for-testing/) 下载对应版本的 chromedriver。框架总是把这个路径交给 Selenium，所以 Selenium 不会在运行时自己去下载驱动。没配就报错；版本对不上时 chromedriver 当场就会说，框架立刻报错并说明，不会等满超时。
- **WebView 要能被调试**：App 的调试包里调用 `WebView.setWebContentsDebuggingEnabled(true)`。模拟器（userdebug 系统）上所有 WebView 本来就能调试。
- **等多久、哪个进程**：`android_webview(timeout=60)` 等更久；WebView 不在 App 的主进程里时，用 `android_webview(process='com.example.shop:web')` 指明。
- 用例结束时框架关掉这些网页会话。同一条用例可以接多次（比如换了一个网页）。

用例失败时，每个接上的网页会话另外留下：

| 证据 | 内容 |
|---|---|
| 网页的 HTML | 失败时网页的完整 HTML，路径写在报告里。原样保存、不脱敏：页面里内联的令牌会留在文件里，只作为私有制品保存 |
| JavaScript 控制台 | 用例期间的浏览器日志（console 输出、未捕获的异常），错误和警告排在前面，凭据先脱敏，直接引用在报告里。最多 200 行 |

取这些时，向 chromedriver 的每个请求最多等 30 秒，每个网页会话全部加起来最多 60 秒；一个请求没有应答，这个会话后面的就不再问，日志里有一条警告。

在网页里查找落空（`find_element` 抛出 `NoSuchElementException`、`WebDriverWait` 超时，或者断言里写的 `find_elements` 是空的），在那个网页的 HTML 里按名字找：CSS 选择器里的 `#id` 和 `[name=...]`、`[aria-label=...]`、`[data-testid=...]` 这类属性值，`By.ID`、`By.NAME`、链接文字，XPath 里引号中的值。有同名元素判为定位写错，没有判为待确认，没取到 HTML 就说没取到。规则和 iOS 的 App 内 H5 完全一样。只有 `android_webview` 接上的会话会被记录，用例里别的 Selenium 驱动（比如桌面浏览器）不受影响。

## 手机 Chrome 里的网站

测手机网站本身（不是 App），把 `package` 换成 `browser: Chrome`，同样配上 `chromedriver`（版本对 Chrome 的版本）。这时 `android_webview()` 不是接上某个 App，而是新启动手机上的 Chrome：

```yaml
android:
  serial: emulator-5554
  browser: Chrome                 # 不和 package、app_path 一起写
  chromedriver: tools/chromedriver
```

```python
from selenium.webdriver.common.by import By


def test_search(android_webview):
    web = android_webview()       # 一个干净的 Chrome
    web.get('https://shop.example/')
    web.find_element(By.CSS_SELECTOR, 'input[name="q"]').send_keys('shoes')
    assert web.find_elements(By.CSS_SELECTOR, '[data-testid="result"]')
```

- **每条用例一个干净的 Chrome**：chromedriver 启动 Chrome 时默认清掉它的应用数据，cookie、本地存储都不会从上一条用例带过来。
- **证据和归因**和 App 内的 H5 一样，只是归因说的是"网站"而不是"App"。没有被测 App，Chrome 自己崩溃不算网站的缺陷；logcat 里的崩溃行照样留作证据。
- `android` 照样可用：设备锁、截图和控件树都来自它，要操作 Chrome 自己的原生界面（权限弹窗之类）也用它。
- 桌面浏览器里的手机模拟（[Web 自动化](web.md)）不等于手机上的 Chrome：输入法、视口、触摸、系统弹窗都可能不一样。要确认手机 Chrome 上的行为，用这里的写法。

## 设备一次只给一条用例

`android` 在用例期间持有资源锁 `device:<serial>`。并行运行（`--workers`）时，用同一台设备的用例轮流跑，不会两条同时点同一个屏幕；同一台机器上的两次运行也一样。一次运行的所有 worker 用的是同一个 `serial`，所以对一台设备开 `--workers` 不会更快；要用多台设备，每台设备单独跑一次（用 `ANDROID_SERIAL` 指定），再合并报告，见 [在真机上跑](devices.md#多台设备)。

## 失败时的证据

用例失败的那一刻（App 还没被停掉），框架取下：

| 证据 | 内容 |
|---|---|
| 截图 | 失败时的屏幕，嵌在报告里 |
| 控件树 | `dump_hierarchy()` 的 XML，路径写在报告里 |
| logcat | 用例开始以来（按设备时间）被测 App 自己的日志行，以及所有崩溃（`AndroidRuntime`）和 ANR 行，凭据先脱敏，直接引用在报告里。最多 300 行：崩溃和 ANR 行总是保留，其余留给最近的行 |

每一项单独取：截图失败了，日志照样有。截图和控件树每个最多等 30 秒（uiautomator2 自己要等 5 到 10 分钟）；截图没有应答，控件树就不再问，日志照样取，日志里有一条警告写明是哪一个没应答。

## 失败归因

| 情况 | 归因 |
|---|---|
| logcat 里有被测 App 的 `FATAL EXCEPTION` 或 `ANR in <包名>` | **产品缺陷**（确定）。之后不论什么失败——控件找不到、超时——都是崩溃的后果。别的 App 崩溃不算 |
| 选择器什么也没找到，但当时控件树里有同名控件（文字、content-desc、resource-id 或 id 名相同） | 用例自身：选择器写错或过时（属性、层级、序号不对），App 没问题 |
| 选择器什么也没找到，控件树里也没有同名控件 | **待确认**：控件可能被删掉或改了名，也可能界面还没走到这一步。看截图和控件树 |
| 选择器什么也没找到，失败时又没能取到控件树 | **待确认**，理由里写明没能取到控件树：没有看过，就不说"没有同名控件" |

`click()` 这类找不到就报错的操作，以及 `assert android(...).exists`、`assert android(...).wait()` 这类断言都这样判：断言失败时，断言里写的那个选择器就是要诊断的那次查找。只是用 `if android(...).exists:` 找一下可选的弹窗、没找到，不算失败，也不会被拿来解释别的失败。

"同名"按选择器里的 `text`、`description`、`resourceId`（及其 `:id/` 后面的名字）比较，XPath 按其中引号里的值比较，不区分大小写。拿不准时不往"不是产品问题"那边判。

## App 性能

冷启动、温启动、一个场景里的帧耗时和卡顿帧、CPU、内存，在同一套用例里量，写成判定，和本设备的基准比：见 [App 性能](performance.md)。

## 和 Appium 比

同一台模拟器上的实测（[决策 14](../design/decisions/14-技术方案与实施计划.md) 末尾）：单次操作两者在同一量级，查找、读文字、截图 Appium 略快，建会话和取控件树 uiautomator2 快。选 uiautomator2 的理由不是速度，而是 Python 直接调用、不用起 Node 服务端、依赖少得多。要上云真机，或者想和 iOS 共用一套写法，可以用 Appium 自己写 pytest 用例：框架没有集成 Appium，但判定（`that()`、判定清单、报告）照样能用。

## 在 CI 上跑

GitHub Actions 的 Linux runner 支持 KVM，可以起 Android 模拟器（例如 `reactivecircus/android-emulator-runner`）；本框架自己的 CI 就这样跑 Android 的验收用例。没有 KVM 的机器上模拟器慢到不可用，改用真机或云真机。
