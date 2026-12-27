# Web 自动化

Playwright 原样使用，框架补上判定、失败现场和归因。

## 安装

```shell
pip install intellipandora[web]
python -m playwright install chromium     # 浏览器版本由 Playwright 版本锁定
```

**直接写 Playwright。** 用 pytest-playwright 的 `page`、`context`、`browser` fixture，以及它自带的 `--browser`、`--headed`、`--device` 等选项，没有要另学的 API：

```python
from playwright.sync_api import Page, expect

def test_pay(page: Page):
    page.goto('/checkout')                                  # base_url 来自 conf
    page.get_by_role('button', name='付款').click()
    expect(page.locator('#amount')).to_have_text('100.50')
```

用 `ipandora run` 跑，框架会多做这几件事：

- **`expect` 算判定。** 每个成立的 `expect` 都会记为一条判定，进入判定清单，比如 `expect locator('#amount') to_have_text '100.50'`。所以只用 `expect` 写的用例不会被判为零判定；把期望值改弱了，基线比对也看得出来。失败的 `expect` 记为失败的判定，带着 Playwright 自己的报错信息。
- **失败现场。** 失败时自动截图并保留 trace。截图直接嵌在报告里，trace 给出打开命令 `playwright show-trace "<路径>"`。每次运行用自己的目录，归档的报告链接不会被下一次运行冲掉。
- **失败时页面上有什么，文本形式。** 用例失败时，它开着的每个页面（包括 `page_as()` 打开的、子 frame 里的、用 `page.set_content()` 直接填进内容的；只有新开出来、什么都没放的空白页除外）都留一份无障碍快照：标题、链接、按钮及其状态、输入框里的值、提示信息，通常几十行。报告的"失败现场"里可以展开看；整份存成 `.aria.yaml` 文件；agent 通过 `explain_failure` 拿到的失败条目里有 `pages`（地址、快照开头、文件路径）。"按钮点不了"的失败，页面上写的"支付服务不可用"就在这里。

  ```text
  # Checkout – Shop
  # https://shop.test/checkout
  - heading "Checkout" [level=1]
  - textbox "Email": ann@example.invalid
  - textbox "Password": ***REDACTED***
  - button "Pay 100.00" [disabled]
  - alert: Payment service unavailable
  ```

  快照会把输入框的值原样写出来，所以敏感输入框的值要替换掉。按两样认：类型（`type=password`），以及名字——`name`、`id`、`autocomplete` 里有 `password`、`pwd`、`secret`、`token`、`otp`、`cvv`、`cvc`、`card-number`、`pin` 等字样的输入框和文本域。按名字认是因为"显示口令"之后口令框的类型就是 `text` 了。**两样都认不出来的敏感输入框（比如 `name="field7"` 的口令框）不会被替换**：给它一个说得出用途的名字。

  页面上开着 `alert()` / `confirm()` 时取不到快照（对话框开着，页面不执行脚本），那一行会写明；这时看截图和 trace。

  **对话框要么不监听，要么在监听里处理掉。** 没有 `page.on('dialog', ...)` 时 Playwright 自己会关掉对话框；一旦注册了监听而监听里既不 `accept()` 也不 `dismiss()`，对话框就一直开着，页面不再应答。这时带时限的操作（`click(timeout=...)`）到时限会报超时，但 **Playwright 的 `expect()` 不受它自己的 `timeout` 约束，会一直等**（1.64、1.65.2 实测：`timeout=500` 的 `to_be_visible`，40 秒以上还在等）。框架自己对页面的每一次读取都有时限，不会让运行卡在取证上；用例本身卡住的情况，用 `--timeout` 给单条用例设上限（见[并行与超时](parallel.md)）。
- **选择器失效还是元素真没了。** 选择器找不到元素时，框架不会一律算成用例的问题：
  - 用例通过时，会记住每个选择器指向的是什么元素（角色和无障碍名称，例如 `button "付款"`）。
  - 下次找不到时，在页面上按这个角色和名称再找一次。
  - **找到了**：说明元素还在，只是选择器过时了，归为用例自身的问题（harness），改选择器即可。
  - **找不到**：归为"待确认：可能是产品缺陷"，附截图。按钮被删、被改名，正是这种情况。
  - **从没记录过**：同样是"待确认"。
  - 拿不准的时候，结论不会往"不是产品的问题"那边归。
- **并行。** `--workers 4` 同样适用，每个进程一个浏览器，每条用例一个新的上下文，结论和串行一致。

**配置**（`conf/config.yaml` 或 `conf/<env>.yaml`）只是 pytest-playwright 选项的默认值；命令行显式给的 `--base-url` / `--browser`，以及用例项目 conftest 里的 `browser_context_args`，优先级更高：

```yaml
web:
  base_url: https://staging.example.com
  browser: chromium          # chromium | firefox | webkit
  viewport: {width: 1280, height: 720}
```

**地址要等环境起来才知道的**（端口由 Docker 分配），在 `conftest.py` 里重写 `base_url` 夹具，`page.goto('/checkout')`、`page_as('buyer', '/orders/7')` 都用它：

```python
import pytest


@pytest.fixture(scope='session')
def base_url(shop):                       # shop：起环境的夹具，见"依赖环境"
    return shop.url('web', 8080)
```

**页面上的值和接口的值用同一套判定**：`that(page.locator('#amount').inner_text(), '页面金额') == field(r, 'data.amount')`。

**需要知道的：**

- 浏览器是运行时下载的，默认来自微软的 CDN。内网环境用 `PLAYWRIGHT_DOWNLOAD_HOST` 指向镜像，或者用 `--browser-channel chrome` 改用系统安装的 Chrome。
- 用 Firefox 或 WebKit 时，装浏览器要带上系统库：`python -m playwright install --with-deps firefox webkit`。WebKit 在 Linux 上缺系统库时启动不了，报 "Host system is missing dependencies"，并列出要装的包。
- 页面快照、失败归因、无障碍检查在 Firefox 和 WebKit 上和 Chromium 一样（2026-12-21 本地验证，框架自己的 CI 只装 Chromium）；Web 性能的差别见[浏览器之间的差别](web-performance.md#浏览器之间的差别)。
- WebKit 不等于真正的 Safari。必须在 iPhone 的 Safari 上验证的场景，见 [iOS 自动化](ios.md) 的“Safari 里的网站”；桌面 Safari 请用 Selenium + safaridriver，判定层（`that()`、判定清单、报告）照样能用。
- Python 版 Playwright 没有截图比对（`expect(page).to_have_screenshot()` 只在 Node.js 版里有），用框架的 `matches_golden()`，见[图像判定](visual.md)。
- 同步 API 不能在 asyncio 里用，会直接报错 "It looks like you are using Playwright Sync API inside the asyncio loop"。async 用例请用异步 API。
- 公开站点的完整示例见 `examples/web/test_todomvc.py`。
