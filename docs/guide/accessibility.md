# 无障碍检查

在用例的 Playwright 页面上按 WCAG 规则检查，结果写成判定：页面违反了规则，判定不成立，归为产品缺陷。已有的页面往往有一批老问题，可以先把它们记成基准，只拦新增的，再慢慢修。设计见 [决策 28](../design/decisions/28-无障碍检查.md)。

规则引擎是 [axe-core](https://github.com/dequelabs/axe-core)（Deque 维护，大多数无障碍工具都基于它）。它随框架一起安装，不用另外下载；框架每次使用前核对它的 SHA-256。

## 写用例

```python
from ipandora.core import a11y
from ipandora.core.assertion import assert_all


def test_checkout_is_accessible(page):
    page.goto('https://shop.example/checkout')
    found = a11y.scan(page)
    assert_all(found.no_violations('serious'))
```

- `a11y.scan(page)` 检查页面**现在的样子**：先走到要查的状态（打开弹窗、填了一半的表单），再扫。
- `found.no_violations(impact)`：没有达到这个程度的违反。程度从轻到重是 `minor`、`moderate`、`serious`、`critical`，默认 `serious`。
- 判定不成立时，实际值一栏按程度列出每条规则和违反它的元素：

```
3 条规则违反：button-name（致命，1 处：#go）；image-alt（致命，1 处：#hero）；color-contrast（严重，1 处：#price）
```

报告的"失败现场"里引用了这次扫描：每条规则的说明、修法链接、违反它的元素和 HTML 片段（每条规则最多 5 处、最多 40 条规则，完整的在用例的产物 `a11y-violations` 里）。

## 查什么

| 参数 | 默认 | 说明 |
|---|---|---|
| `tags=` | `a11y.TAGS`：`wcag2a`、`wcag2aa`、`wcag21a`、`wcag21aa` | 规则集，axe-core 的标签。多数法规和合同要求的是 WCAG 2.1 AA |
| `include=` / `exclude=` | 整个页面 | CSS 选择器的列表：只查某一块，或者跳过第三方的组件 |
| `frames=` | `True` | 连页面里的 iframe 一起查，同源和跨源的都查。iframe 里的元素写成 `#pay >>> #card`（先是 iframe，再是它里面的元素） |
| `disable=` | 无 | 按规则 id 关掉规则，例如 `['color-contrast']` |
| `name=` | 页面地址的路径（`/checkout`） | 基准按它存；同一个页面在 dev 和 staging 上共用基准 |

规则集、关掉的规则、只查或跳过的部分、axe-core 的版本都写在判定文字里：

```
/checkout 没有严重及以上的无障碍违反（axe-core 4.14.1 wcag2a,wcag2aa,wcag21a,wcag21aa，关闭 color-contrast）
```

所以关掉一条规则、换一个规则集、缩小范围、降低程度，判定文字都会变，`--fail-on-weakened` 会把它当作判定改变拦下。

参数写错会直接报错，不会变成"没有违反"：`tags=` 里有 axe-core 没有的标签（`wcag2AA` 应为 `wcag2aa`）、`disable=` 里有它没有的规则、`include=` 里有一个选择器没匹配到元素，或者选出来一条规则都没有执行。

**页面上什么都没有**（单页应用还没渲染完）也会报错，先等到有内容再扫描。扫描的页面响应是 4xx、5xx 时照常检查，判定的证据里会写明状态码。

axe-core 没有给出严重程度的违反，`no_violations()` 用哪个程度都算在内：不知道多严重，不等于不严重。

## 老页面：只拦新增的

```python
def test_checkout_no_new_problems(page):
    page.goto('https://shop.example/checkout')
    assert_all(a11y.no_new_violations(a11y.scan(page)))
```

- **第一次**没有基准，判定是缺口，不算通过也不算失败。
- `ipandora run --update-baseline` 把这次查到的每一处违反（哪条规则、哪个元素）写进 `conf/a11y_baseline.json`，和判定基线、性能基准、契约基准一起。把它和用例一起提交。
- 之后：基准里有的照旧存在，判定成立；多出来的判定不成立，写明是哪条规则、哪个元素；修好的会列出"已修好 N 处"。
- 同一条用例里扫描同一个页面的两种状态（比如展开菜单前后），用 `name=` 分开：不分开，录基准时后一次会盖掉前一次。
- 基准是按另一个规则集录的（比如后来加了 `wcag21aa`），比不了，判定不成立，要重新录基准。
- 判定文字里写着基准的摘要。手改基准文件，判定文字就变了。

元素按 axe-core 给的选择器认（`#hero`、`main > form > input:nth-child(2)`）。页面结构变了，同一个元素可能换了选择器，会显示成"新增一处、修好一处"。给关键元素加上 `id` 能让它稳定。

## 归因

| 情况 | 归因 |
|---|---|
| 只有无障碍判定不成立 | 产品缺陷（高置信）：页面违反了规则 |
| 页面没有应答（常见原因是对话框开着） | 环境（中置信）：什么都没查到 |
| 页面是空的，或者没有规则可跑 | 测试代码（中置信）：扫描得太早，或者 `disable=` 关掉了全部规则 |
| `include=` 的选择器一个元素也没匹配到 | 测试代码（中置信）：选择器写错了，或者页面还没走到那一步 |
| 框架安装里的 axe-core 不是准入的那个文件 | 环境（高置信）：重装框架 |

## 需要人看的

axe-core 只把它确定的问题报为违反。它判断不了的——比如文字压在背景图上，对比度算不出来——单列为"需要人看"：

- 报告的"失败现场"里列出这些规则、元素和 axe-core 给的原因（`Element's background color could not be determined due to a background image`）；
- 判定的实际值里提一句"另有 N 条规则需要人看（不进判定，见报告）"；
- **不进判定，也不进基准**：同一个页面不会时而通过时而失败。

## 没有查到的 iframe

查之前要把 axe-core 放进每个 iframe，嵌套的、`srcdoc` 写在页面里的都算。某个 iframe 放不进去（比如正在跳转），判定的实际值和报告里会写"iframe … 没有查到"，不会悄悄跳过。

**沙箱 iframe 查不了**：`sandbox` 属性里没有 `allow-same-origin` 的 iframe，来源是不透明的，axe-core 在里面读不了父页面，结果交不回来。这种 iframe 会写成"沙箱 iframe … 没有查到"。要查它的内容，单独打开它的地址再扫。

## 限制

- **iframe 的来源**：跨源的 iframe 也查。axe-core 在各 frame 之间用 postMessage 通信，框架只放行这个页面自己的那几个 frame 的来源，不放行所有来源。`frames=False` 时判定文字里写"不含 iframe"。
- **不等于完整的无障碍评估**：自动规则能发现的大约是三到四成的问题。键盘操作顺序、读屏软件读出来是否通顺、内容是否易懂，仍要人来看。
- **页面的内容安全策略（CSP）不影响检查**：axe-core 经 Playwright 的调试通道放进页面，不走页面自己的脚本加载。
- **只在 Playwright 的同步接口上能用**：Chromium 验证过；Firefox、WebKit 按设计能用，没有验证。
