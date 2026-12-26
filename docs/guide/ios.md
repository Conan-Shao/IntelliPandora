# iOS 自动化

用 [Appium](https://appium.io) 的 XCUITest 驱动测 iOS App：用例拿到的就是 Appium Python 客户端的 `WebDriver`，写法照它自己的文档；框架负责 App 的生命周期、同一台设备一次只给一条用例、失败时的证据，以及失败归因。设计依据见 [决策记录 14](../design/decisions/14-技术方案与实施计划.md) §6。

## 安装

```shell
pip install 'intellipandora[ios]'
```

这一组只装 Python 客户端（Appium-Python-Client）。用例通过它连一台 **Mac 上运行的 Appium 服务**，服务和驱动按 Appium 的文档在那台 Mac 上安装：

```shell
npm install -g appium@4.1.0
appium driver install xcuitest@13.9.4
appium --address 127.0.0.1 --port 4723
```

这两个版本是本框架准入的（见[组件登记](../security/components.md)"iOS 验收作业专用"）：appium 4.0.1 起带的 ws 修了一条高危漏洞，4.1.0 去掉了有漏洞的 minimatch。CI 关闭期间升级，appium 4.1.0 和驱动 13.9.4 只在本地确认过服务能启动、能认出驱动，还没在 CI 的 iOS 验收作业里跑过；之前在那里验证过的驱动是 13.5.0。Appium 4 要求 Node 22.22.2 以上的 22.x 或 24.15.0 以上的 24.x；它的默认日志级别是 info，排查问题时启动加 `--log-level debug`。Mac 上要有 Xcode：XCUITest 驱动第一次建会话时用 xcodebuild 编译 WebDriverAgent，装到模拟器或设备上运行，界面操作都经过它。

- **模拟器**：不需要苹果开发者账号。`xcrun simctl list devices` 看可用的模拟器和 UDID。
- **真机**：WebDriverAgent 要签名，需要开发者账号和描述文件；设备上要打开的设置、签名、iOS 18 起的隧道，以及哪些证据在真机上取不到，见 [在真机上跑](devices.md#ios-真机)。

## 配置

在环境的 `conf/<env>.yaml`（或项目的 `conf/config.yaml`）里：

```yaml
ios:
  server: http://127.0.0.1:4723    # Appium 服务的地址（默认）
  udid: 8C1F1C1E-...               # 模拟器或设备的 UDID；不写：用 $IOS_UDID
  bundle_id: com.example.shop      # 被测 App（测 Safari 里的网站时换成 browser: Safari，见下文）
  app_path: build/Shop.app         # 可选：会话开始时安装，相对项目根目录（模拟器用 .app，真机用 .ipa）
  device_name: iPhone 16           # 可选：没有 UDID 时按名字和版本挑模拟器
  platform_version: '18.2'
  capabilities:                    # 可选：其余 Appium 能力，原样传过去
    appium:wdaLaunchTimeout: 120000
  keep_app: false                  # true：用例结束后不关 App
```

## 写用例

```python
from appium.webdriver.common.appiumby import AppiumBy


def test_login(ios):
    ios.find_element(AppiumBy.ACCESSIBILITY_ID, 'Login').click()
    ios.find_element(AppiumBy.ACCESSIBILITY_ID, 'user').send_keys('alice')
    assert ios.find_elements(AppiumBy.ACCESSIBILITY_ID, 'Welcome')
```

- `ios` 是 `appium.webdriver.Remote`。每条用例开始前 App 先关掉再拉到前台，并回到原生界面（上一条用例可能停在 App 的网页里）；结束后关掉。
- 一次测试会话只建一个 Appium 会话（建会话、编译 WebDriverAgent 要几十秒）。需要会话范围的驱动（比如在 fixture 里先登录一次），用 `ios_driver`：它不启动、不关闭 App，也不加锁。
- `find_element`、`WebDriverWait`、`execute_script('mobile: ...')` 等都是 Appium 客户端和 Selenium 自己的接口，框架不包一层。
- 优先用 accessibility id 定位（`AppiumBy.ACCESSIBILITY_ID`）：它是开发者给控件起的名字，界面改版时最稳定，失败归因也最准。

## App 内的 H5 页面

混合 App 里用 WKWebView 显示的网页，用 Appium 自己的接口切进去，之后按网页的写法定位：

```python
from appium.webdriver.common.appiumby import AppiumBy


def test_pay_in_the_cart_page(ios):
    ios.find_element(AppiumBy.ACCESSIBILITY_ID, 'Cart').click()
    webview = next(c for c in ios.contexts if c.startswith('WEBVIEW'))
    ios.switch_to.context(webview)
    ios.find_element(AppiumBy.CSS_SELECTOR, '[data-testid="pay"]').click()
    ios.switch_to.context('NATIVE_APP')
    assert ios.find_elements(AppiumBy.ACCESSIBILITY_ID, 'Paid')
```

- **网页要能被调试**：iOS 16.4 起，App 要在 WKWebView 上设 `isInspectable = true` 才能被切进去。只在调试包里设，正式包不要开。
- **控制台**：要拿到网页的 JavaScript 控制台，在 `capabilities` 里加 `appium:showSafariConsoleLog: true`。
- **切换后可能还没加载完**：页面加载需要时间，等页面里一个确定的元素出现再继续操作。

框架跟着 `switch_to.context(...)` 记住用例当前在原生界面还是在网页里。用例在网页里失败时，除了截图和原生控件树（框架会临时切回原生界面去取，取完切回网页），还会留下：

| 证据 | 内容 |
|---|---|
| 网页的 HTML | 失败时网页的完整 HTML，路径写在报告里。原样保存、不脱敏：页面里内联的令牌会留在文件里，只作为私有制品保存 |
| JavaScript 控制台 | 用例期间网页的控制台输出，错误和警告排在前面，凭据先脱敏，直接引用在报告里。最多 200 行 |

在网页里查找落空（CSS 选择器、XPath、链接文字），归因方法和原生界面一样，只是改为在网页的 HTML 里按名字找。在哪个网页里查的，就看哪个网页：`els = ios.find_elements(...)` 之后切回原生界面再 `assert els`，失败时框架会切回那个网页取 HTML，取完再切回来。"名字"包括：

- 选择器里的 `#id`，以及 `[name=...]`、`[aria-label=...]`、`[data-testid=...]` 这类属性值；
- 链接文字。

HTML 里有同名元素，就判为定位写错；没有，就判为待确认。HTML 里比较的属性有 id、name、aria-label、data-testid、placeholder、title、alt、value，再加上元素自己的文字。控制台里的 JavaScript 错误只作为证据，不单独决定归因：页面报错不一定是用例失败的原因。

## Safari 里的网站

测手机网站本身（不是 App），把 `bundle_id` 换成 `browser: Safari`：会话开始时 Appium 启动 Safari，用例一开始就在网页里，用 WebDriver 的写法就行：

```yaml
ios:
  udid: 8C1F1C1E-...
  browser: Safari                  # 不和 bundle_id、app_path 一起写
  capabilities:
    appium:showSafariConsoleLog: true
```

```python
from appium.webdriver.common.appiumby import AppiumBy


def test_search(ios):
    ios.get('https://shop.example/')
    ios.find_element(AppiumBy.CSS_SELECTOR, 'input[name="q"]').send_keys('shoes')
    assert ios.find_elements(AppiumBy.CSS_SELECTOR, '[data-testid="result"]')
```

- **每条用例开始前**：框架清掉上一条用例停留页面所在站点的 cookie，再打开空白页。这不是完全重置：别的站点的 cookie、页面的本地存储还在。用例之间必须完全隔离的，在用例里自己清，或者每次用新的模拟器。
- **证据和归因**和 App 内的 H5 一样：网页的 HTML、JavaScript 控制台、截图，以及 Safari 的原生控件树；查找落空时在 HTML 里按名字找。归因说的是"网站"，不是"App"。
- **Safari 崩溃不算网站的缺陷**：没有被测 App，崩溃报告不归到任何一条用例上；设备日志里的崩溃行照样留作证据。
- 桌面浏览器里的 WebKit（[Web 自动化](web.md) 的 `browser: webkit`）不等于 iPhone 上的 Safari：排版、输入法、视口、触摸事件都可能不一样。要确认手机 Safari 上的行为，用这里的写法。

## 设备一次只给一条用例

`ios` 在用例期间持有资源锁 `device:<udid>`。并行运行（`--workers`）时，用同一台设备的用例轮流跑。一次运行的所有 worker 用的是同一个 `udid`，所以对一台设备开 `--workers` 不会更快；要用多台模拟器或设备，每台单独跑一次（每台一个环境文件，写各自的 `udid` 和不同的 `appium:wdaLocalPort`），再合并报告，见 [在真机上跑](devices.md#多台设备)。

## 失败时的证据

用例失败的那一刻（App 还没被关掉），框架取下：

| 证据 | 内容 |
|---|---|
| 截图 | 失败时的屏幕，嵌在报告里 |
| 元素树 | `page_source` 的 XML，路径写在报告里 |
| 设备日志 | 用例开始以来被测 App 自己的日志行（按进程名、pid、bundle id），以及所有崩溃行，凭据先脱敏，直接引用在报告里。最多 300 行：崩溃行总是保留，其余留给最近的行 |
| 崩溃报告 | 用例期间生成的、属于被测 App 的崩溃报告（.ips 或旧的文本格式），原文脱敏后存成证据文件（`crash-report`），不论算不算崩溃 |

取证时，向 Appium 服务的每个请求最多等 30 秒，全部加起来最多 60 秒；服务一个请求没有应答，后面的就不再问。取不全的，日志里有一条警告，写明是哪个请求没有应答。用例自己的命令不受这个时限影响。

日志和崩溃报告取自 Appium 服务的 `syslog`、`crashlog` 两个日志。用例开始时框架先把它们读空一次，所以失败时读到的只是这条用例期间的：上一条用例留下的崩溃不会算到这一条头上。每一项单独取：截图失败了，日志照样有。

## 失败归因

| 情况 | 归因 |
|---|---|
| 用例期间有被测 App 的崩溃报告 | **产品缺陷**（确定）。被系统看门狗以 `0x8badf00d` 终止的（主线程卡住太久）写作"App 无响应，被系统看门狗终止"。之后不论什么失败——元素找不到、等待超时——都是崩溃的后果。别的 App 的崩溃不算；进程没有崩溃的报告也不算：报告标了 `isNonFatal`（进程继续运行）或 `isSimulated`，文本格式写着 "NON-FATAL CONDITION" 或 "SIMULATED (this isn't a crash)"——模拟器上的 Safari 就会一边写这样的 EXC_GUARD 报告一边照常工作 |
| 查找什么也没找到，但当时元素树里有同名元素（name、label 或 value 相同；在网页里查找的——App 内的 H5 或 Safari 里的网站——看网页的 HTML） | 用例自身：定位写错或过时，App（或网站）没问题 |
| 查找什么也没找到，元素树里也没有同名元素 | **待确认**：元素可能被删掉或改了名，也可能界面还没走到这一步。看截图和元素树 |
| 查找什么也没找到，失败时又没能取到元素树（或网页的 HTML） | **待确认**，理由里写明没能取到：没有看过，就不说"没有同名元素" |

以下几种失败都这样判：

- `find_element` 找不到就抛出 `NoSuchElementException`；
- `WebDriverWait` 等到超时；
- `assert ios.find_elements(...)` 这类断言：断言失败时，断言里写的那个定位就是要诊断的那次查找。

只是用 `find_elements` 找一下可选的弹窗、没找到，不算失败，也不会被拿来解释别的失败。

"同名"按定位里的名字比较：accessibility id、id、name 直接比较；iOS predicate、class chain 和 XPath 按其中引号里的值比较；都不区分大小写。按类型定位（`CLASS_NAME`）没有名字可比，判为待确认。

## App 性能

冷启动、温启动（黑盒计时），场景里的 CPU、内存和卡顿（Instruments 的 Activity Monitor、Animation Hitches 模板），写成判定，和本设备的基准比：见 [App 性能](performance.md#ios)。模拟器上要给 Appium 加 `--allow-insecure xcuitest:perf_record`。

## 在 CI 上跑

iOS 模拟器只能在 macOS 上运行。GitHub Actions 的 macOS runner 自带 Xcode 和模拟器；私有仓库的 macOS 分钟数按 Linux 的 10 倍计费，按需触发即可。
