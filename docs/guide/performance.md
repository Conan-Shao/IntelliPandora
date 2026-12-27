# App 性能

在 Android 和 iOS 的端到端用例里量 App 的冷启动、温启动，以及一个场景里的帧、卡顿、CPU 和内存，结果写成判定：和功能判定一样进判定清单、进基线，预算放宽或基准改大会被 `--fail-on-weakened` 拦下。设计见 [决策 20](../design/decisions/20-App性能方案.md)。

Web 页面的加载和交互性能见 [Web 性能](web-performance.md)，判定规则和基准文件与这里相同。

同一组函数，传 `android` 就在 Android 上量，传 `ios` 就在 iOS 上量；iOS 的采集方式和指标不同，见下面的 [iOS](#ios)。

Android 上不用装别的东西：命令是系统自带的 `am start -W`、`dumpsys gfxinfo`、`dumpsys meminfo` 和 `/proc`，经 `android` fixture 背后的 uiautomator2 在设备上执行，设备上不装任何东西。先按 [Android 自动化](android.md) 配好 `android.package` 和设备。

## 写用例

```python
from ipandora.core import perf
from ipandora.core.assertion import assert_all


def test_cold_start(android):
    starts = perf.cold_start(android)                 # 冷启动 7 次，第一次是预热，不计
    assert_all(
        starts.at_most(800),                          # 绝对预算：中位数不超过 800 ms
        perf.no_regression(starts),                   # 和本设备的基准比
    )


def test_feed_scroll(android):
    feed = perf.scenario(android, lambda: android.swipe_ext('up'), runs=5)
    assert_all(
        feed.janky_ratio.at_most(0.05),               # 卡顿帧比例的中位数不超过 5%
        perf.no_regression(feed.frame_p90),
        perf.no_regression(feed.memory),
    )
```

Android：

| 函数 | 量什么 | 怎么量 |
|---|---|---|
| `perf.cold_start(android, runs=7)` | 冷启动耗时（ms） | `am start -W -S`：先杀进程再启动，读 `TotalTime`。默认启动 `android.package` 的桌面入口 Activity，`activity=` 可以指定 |
| `perf.warm_start(android, runs=7)` | 温启动耗时（ms） | 按 HOME 退到后台，进程还在，`am start -W` 再拉起。系统可能把它记成 HOT |
| `perf.scenario(android, action, runs=5)` | 场景里的帧、CPU、内存 | 每次执行 `action` 前 `dumpsys gfxinfo <包名> reset`，执行后读帧统计；CPU 是这段时间里 App 进程的 utime + stime 除以时长（一个核的百分比）；内存是执行后的 PSS（MB） |

第一次总是预热，不算样本；`warmup=` 可以多预热几次（`runs` 要大于它）。刚开机的设备头几次启动明显慢——框架自己的 CI 上，模拟器开机后 Settings 的前两次冷启动是 1165、1177 ms，之后是 694–1010 ms，只预热一次时离散 39%，判成了"测量不稳定"。`scenario` 返回的对象上每项指标一个属性：`janky_ratio`（卡顿帧比例）、`frame_p50` / `frame_p90` / `frame_p99`（帧耗时，ms）、`cpu`（%）、`memory`（MB）。这一次场景没画出任何帧时，帧指标不出现，用到它会报"not measured"。

同一条用例里量两个场景，用 `prefix=` 分开它们在基准里的名字，`label=` 给判定文字加前缀：

```python
def test_login_and_feed(android):
    login = perf.scenario(android, lambda: android(text='登录').click(), runs=4, prefix='login_', label='登录 ')
    feed = perf.scenario(android, lambda: android.swipe_ext('up'), runs=5, prefix='feed_', label='首页 ')
    assert_all(perf.no_regression(login.frame_p90), perf.no_regression(feed.frame_p90))
```

不分开会直接报错，两次测量会共用、并互相覆盖同一个基准。同一条用例里量两次启动也一样，用 `key=` 分开，名字以 `cold_start` 结尾才沿用它的最小变化量：

```python
def test_two_entries(android):
    home = perf.cold_start(android, key='home_cold_start', name='首页冷启动')
    pay = perf.cold_start(android, activity='.PayActivity', key='pay_cold_start', name='收银台冷启动')
    assert_all(perf.no_regression(home), perf.no_regression(pay))
```

两种写法会报错，因为它们怎么量都能过：

- 比例的预算大于等于 1：`janky_ratio.at_most(5)` 想说 5%，实际是 500%，应写 `at_most(0.05)`。
- 系统回答启动耗时为 0：Activity 本来就在最前面，这一次什么也没启动，不是"0 ms 启动"。

## iOS

```python
from appium.webdriver.common.appiumby import AppiumBy

from ipandora.core import perf
from ipandora.core.assertion import assert_all


def test_cold_start(ios):
    starts = perf.cold_start(ios, until=(AppiumBy.ACCESSIBILITY_ID, 'Inbox'))    # 黑盒计时
    assert_all(perf.no_regression(starts))


def test_feed_scroll(ios):
    feed = perf.scenario(ios, lambda: ios.execute_script('mobile: swipe', {'direction': 'up'}), runs=5)
    assert_all(perf.no_regression(feed.cpu), perf.no_regression(feed.memory),
               feed.hitch_ratio.at_most(5))
```

| 函数 | 量什么 | 怎么量 |
|---|---|---|
| `perf.cold_start(ios)` | 冷启动耗时（ms，**黑盒计时**） | `terminate_app` 关掉 App，计时，`activate_app` 拉起，到 App 在前台为止；给了 `until=(by, value)` 就到那个元素出现为止。包含 Appium 和 WebDriverAgent 的往返开销（几十毫秒），只适合和自己比，判定名字里写着"黑盒计时"。`package=` 是 bundle id，默认 `ios.bundle_id` |
| `perf.warm_start(ios)` | 温启动耗时（ms，黑盒计时） | 按 Home 键退到后台，进程还在，再 `activate_app` |
| `perf.scenario(ios, action, runs=5)` | 场景里的 CPU、内存、卡顿 | 每次执行 `action` 时，经 XCUITest 驱动用 Instruments 的模板录一段 trace（`mobile: startPerfRecord`，即 Mac 上的 `xctrace record`），录完用 `xctrace export` 读出：`cpu`（App 进程的平均 CPU %）、`memory`（物理内存占用的峰值，MB）来自 Activity Monitor 模板；`hitch_ratio`（卡顿时长比：每秒场景里卡顿了多少毫秒）和 `hitches`（卡顿次数）来自 Animation Hitches 模板。`templates=` 可以只录其中一个 |

卡顿时长比是 Apple 的说法（hitch time ratio）：5 ms/s 以下算流畅，5–10 值得注意，10 以上用户能明显感到。

**iOS 上的前提**：

- **trace 只能在 Mac 上读**。`xctrace export` 是 Xcode 的工具，所以用例要和 Appium 服务在同一台 Mac 上跑（`ios.server` 是本机地址）。不满足时 trace 照样录、照样存成证据，但每项指标都是缺口，写明原因，不出通过。
- **模拟器上录性能，Appium 要开 `perf_record`**：`appium --allow-insecure xcuitest:perf_record`（Appium 3 起要带驱动名前缀）。只放开这一项，服务仍只监听本机。真机不需要。
- **模拟器上 CPU 和内存从 Mac 上读**：Instruments 的 Activity Monitor 录不了模拟器（xctrace 报"Activity monitoring service not available on this device"）。模拟器里的 App 就是 Mac 上的一个进程，所以在模拟器上框架不录 Activity Monitor，改用 `ps` 读这个进程：CPU 是场景期间的 CPU 时间除以时长，内存是场景结束时的常驻内存（RSS，判定名字里写明）。这要求用例跑在那台 Mac 上，否则是缺口。
- **模拟器上量不到卡顿**：模拟器的 trace 里有 `hitches-summary` 和各种 `hitches-*-interval` 表，但没有记录每一次卡顿的 `hitches` 表，`hitch_ratio` 和 `hitches` 在模拟器上是缺口，写明原因。卡顿要在真机上量。
- 某个模板在这台设备上录不了（老系统、真机上没有对应的 Instruments 组件），那个模板的指标是缺口，写明驱动的报错；两个模板都录不了，按"采集失败"处理。

每次录的 `.trace` 打成 zip 存进证据，报告里列出路径：解压后用 Instruments 打开，能看到完整的时间线。

## 怎么判

**从不只量一次。** 每项指标是一组样本，判定用中位数。四分位距超过中位数的 25%（`perf.UNSTABLE_SPREAD`），并且超过这项指标的绝对下限（`perf.FLOOR`，冷启动是 50 ms）时，这组数说明不了快慢：判定不成立，写着"测量不稳定"，归因为环境。样本少于 3 个（`perf.MIN_SAMPLES`）不下判定，是缺口。下限这一条是为数值很小的指标设的：100 ms 上下的启动，前后差 26 ms 就是 26%，可它比算作退化的最小变化（50 ms）还小，掩盖不了退化。

**`at_most(预算)`**：中位数不超过绝对预算，单位就是这项指标的单位（`janky_ratio` 是比例，0.05 即 5%）。离散大、但每一次都在预算以内的，照样成立，因为中位数不可能超出；每一次都超出的，照样不成立。绝对预算只在你指定的真机上写：同一个 App 在旗舰机和千元机上差几倍，在模拟器上的绝对数字更没有意义。

**`no_regression(样本)`**：和同一设备、同一条用例、同一项指标的基准比。中位数同时超过两条线才算退化：

| | 相对容差 | 绝对下限 |
|---|---|---|
| 真机 | 基准 × 1.15 | 启动 50 ms、帧耗时 2 ms（p99 是 4 ms）、卡顿帧比例 2 个百分点、内存 5 MB、CPU 5 个百分点、卡顿时长比 2 ms/s、卡顿次数 2 次 |
| 模拟器 / iOS 模拟器 | 基准 × 1.30 | 同上 |

只有相对容差，基数很小的指标一抖就超；只有绝对下限，基数大的指标退化很多也看不出来。两者都可以在调用时改：`perf.no_regression(starts, tolerance=0.1, floor=30)`。`tolerance` 是比例，10% 写 `0.1`；大于 1 会报错。

**判定文字里带着基准、容差和设备**，例如：

```text
冷启动中位数 <= max(基准 612 ms x 1.15, 基准 + 50 ms)（Google Pixel 7 / Android 14）
```

判定清单比较的就是这段文字。绝对预算写成 `冷启动中位数（ms） <= 800`：单位在左边，右边只有数字，判定清单读得出界限——预算从 800 放到 900 记为"放宽"，收紧到 700 记为"收紧"，收紧不算变弱。有人把基准改大、把容差放宽，文字就变了，`--fail-on-weakened` 把它当"判定改变"拦下，要在评审里说明理由。这次量到的中位数、样本范围和上限写在判定的"实际"一栏里，判定清单不比较它，所以每次测得不同不算判定改变。

## 基准

基准存在 `conf/perf_baseline.json`，按"设备签名 → 用例 → 指标"存中位数、样本数、单位、录入日期和 App 版本号（版本号只记录，不参与比较）。设备签名是厂商、型号和系统版本，例如 `Google Pixel 7 / Android 14`；模拟器单独一类，签名以 `emulator` 开头。

- **第一次在一台设备上跑**：没有基准，`no_regression` 是缺口（"冷启动：本设备没有基准"），不算通过也不算失败，报告的"判定缺口"里列出来。
- **录入或接受新的基准**：`ipandora run --update-baseline`。这次运行里，`no_regression` 用自己量到的中位数作基准（和 `matches_golden()` 写基准图的做法一样），所以判定清单（`conf/judgements.json`）和性能基准一起更新，下一次运行做出的判定和清单里的一样。两个文件的改动和用例一起提交，评审时看 diff。
- **只录稳定的数**：测量不稳定的指标不写进基准，命令输出里列出来。只因性能判定失败的用例也会录入：有意接受一次变慢（新功能的代价），就是在评审里看到基准变大并同意它。
- **换了设备**：新设备上没有基准，是缺口，原来那台设备的基准不受影响。但判定清单（`conf/judgements.json`）不分设备：在 A 设备上接受过的"和基准比"判定，到 B 设备上变成缺口，判定清单看到的是这条判定没有了，`--fail-on-weakened` 会把它算作变弱。所以一套性能用例只对着一台（一种）设备做门禁；要在几台设备上跑，各自一套判定清单（`ipandora run --baseline conf/judgements-pixel7.json`），和基准图的做法一样。

性能用例最好单独成套跑：基准和设备绑定，用例在什么设备上跑，基准就是哪台设备的。

## 失败归因

| 情况 | 归因 |
|---|---|
| 只有性能判定不成立，测量稳定，设备是真机 | **产品缺陷**（中等置信度）：性能退化。理由写明指标、中位数、基准、上限和设备 |
| 同上，设备是模拟器 | **待确认**：模拟器的快慢受宿主机影响，理由里给出数字，提示在真机上复测 |
| 不成立的性能判定全是"测量不稳定" | **环境**：样本离散太大，不下结论。换一台空闲的设备、关掉后台任务，或多量几次 |
| 采集本身失败（`am start` 没有启动成功、输出不是该有的样子、场景执行时 App 没有进程，什么都没量到） | **环境**（中等置信度），写明哪一步、设备说了什么；也可能是用例给的 Activity 或包名不对 |
| 量的时候 App 崩溃了 | 按崩溃归因：**产品缺陷** |
| 性能判定和功能判定一起不成立 | 按功能判定归因 |

## 报告

测了性能的用例多一张"性能"表：指标、样本数、中位数（最小–最大）、离散、基准、变化、上限。测量不稳定的一行标成缺口的颜色并写明；退化的一行标红。每次测量的设备命令原始输出存成文件，路径列在表下面。

和上一次运行比较时（`ipandora run --compare-with 上次的report.json`，或本机缓存里同一选择器、同一环境的上一次运行），表里多一列"上次"：同一条用例、同一项指标、**同一台设备**上次测到的中位数和这次相对它的变化；上次那组数不稳定的，写明"上次不稳定"。换了设备的指标这一列是空的。它只是参考，判定仍然只和基准比。

## 限制

- **启动时间是 `am start -W` 的 `TotalTime`**：到 Activity 画出第一帧为止，不是"内容加载完"。App 用 `reportFullyDrawn()` 报告的完全绘制时间现在不读。
- **帧统计来自 `dumpsys gfxinfo`**：只覆盖系统界面框架（HWUI）画的帧。Flutter、游戏引擎和自己管 SurfaceView 的界面，这里看不到它们的帧，帧指标不出现。
- **CPU 是一个核的百分比**：两个核跑满是 200%。只算 App 主进程，不算它的其他进程（`:remote` 之类）。
- **内存是场景执行完后的 PSS**，不是峰值。iOS 上是场景期间物理内存占用的峰值：两个平台的内存不要放在一起比。
- **iOS 的启动是黑盒计时**：Instruments 的 App Launch 模板能给出系统记录的启动阶段，二期没有接（见决策 20 的二期记录），启动性能的判定只和同一设备上的自己比。
- 设备一次只给一条用例（`device:<serial>` 锁），性能用例不会和别的用例在同一台设备上同时跑；但设备上别的 App 和系统任务照常运行，这就是重复测量和不稳定判定要处理的噪声。
- **模拟器上的冷启动和卡顿帧比例多半判不了**：框架自己的 CI 上，共享机器上的模拟器冷启动 Settings 7 次在 764–1656 ms 之间（离散 26%），卡顿帧比例在 4%–32% 之间，都是"测量不稳定"；帧耗时 p50 / p90 是稳定的。启动性能要在真机上测。
- CI 上的模拟器只做相对比较：框架自己的 CI 在模拟器上验收"测得出、稳定、加负载后判得出退化、基准改大被拦下"，不判绝对预算。
