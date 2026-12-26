# 漏洞例外登记

> 只有在**某个已知漏洞还没有修复版本**，或者经评估确认不影响本框架时，才在这里登记例外。例外必须写明理由和到期日。
>
> CI 会读取这张表（`scripts/check_components.py`）：
> - 未过期的例外，会作为 `--ignore-vuln` 传给 pip-audit；
> - **已过期的例外会让 CI 失败**。这样例外就不会悄悄变成永久豁免。
>
> 到期后需要重新评估：要么升级掉，要么续期，续期要重新写理由。

| 漏洞编号 | 组件 | 理由 | 到期日 |
|---|---|---|---|
| CVE-2026-137940 | pillow 13.0.0（PyPI，可选组 `visual`；uiautomator2 也带它进来） | 2026-12-22 公告（GHSA-rr9w-vmjp-9cg9，中危）：`ImageMath` 对模式 `I` 的图像做整除或取模，`INT32_MIN` 除以 -1 时进程崩溃。没有修复版本，13.0.0 是最新版。框架只用 `Image`、`ImageChops`、`ImageDraw`、`ImageFilter`，不用 `ImageMath`；装进来的所有包里也没有别的地方用它（2026-12-26 逐个搜过）。用例自己对不可信的图像调用 `ImageMath` 才会碰到。pillow 出修复版后升级并删除本条。2026-12-26 评估 | 2027-01-26 |
| GHSA-mmhr-3c5m-f64f | soupsieve 2.10（PyPI，`requirements/ci.txt`，只在 Python 3.11.0–3.11.4） | 只在 Python 3.11.0–3.11.4 上（锁文件里 3.11.5 起是修复版 4.0；4.0 和 3.0.2 都要求 Python ≥ 3.11.5，这几个 3.11 补丁版本没有修复版可装）。只随可选组 `[inspect]` 装进来，由 inspect-ai 经 beautifulsoup4 使用；框架不导入 beautifulsoup4 / soupsieve，也不把不可信的 HTML 或 CSS 选择器交给它。公告：Soup Sieve: Polynomial-time denial of service in the descendant combinator（高危）。原来记在"已知但不在扫描范围内的"：扫描只按跑扫描的那个 Python 读锁文件，看不到这一行；2026-12-06 起锁文件的每个分支都扫描，它进了这张表。在这些 Python 版本上装 `[inspect]` 的，建议升级到 3.11.5 以上 | 2027-03-06 |
| GHSA-6655-6qjp-jx7x | soupsieve 2.10（PyPI，`requirements/ci.txt`，只在 Python 3.11.0–3.11.4） | 只在 Python 3.11.0–3.11.4 上（锁文件里 3.11.5 起是修复版 4.0；4.0 和 3.0.2 都要求 Python ≥ 3.11.5，这几个 3.11 补丁版本没有修复版可装）。只随可选组 `[inspect]` 装进来，由 inspect-ai 经 beautifulsoup4 使用；框架不导入 beautifulsoup4 / soupsieve，也不把不可信的 HTML 或 CSS 选择器交给它。公告：Soup Sieve: Exponential ReDoS in selector compilation via \9-run in CSS_ESCAPES/IDENTIFIER（高危）。原来记在"已知但不在扫描范围内的"：扫描只按跑扫描的那个 Python 读锁文件，看不到这一行；2026-12-06 起锁文件的每个分支都扫描，它进了这张表。在这些 Python 版本上装 `[inspect]` 的，建议升级到 3.11.5 以上 | 2027-03-06 |
| GHSA-7g44-g9rc-x53w | soupsieve 2.10（PyPI，`requirements/ci.txt`，只在 Python 3.11.0–3.11.4） | 只在 Python 3.11.0–3.11.4 上（锁文件里 3.11.5 起是修复版 4.0；4.0 和 3.0.2 都要求 Python ≥ 3.11.5，这几个 3.11 补丁版本没有修复版可装）。只随可选组 `[inspect]` 装进来，由 inspect-ai 经 beautifulsoup4 使用；框架不导入 beautifulsoup4 / soupsieve，也不把不可信的 HTML 或 CSS 选择器交给它。公告：Soup Sieve: Uncontrolled recursion in CSS parser lets nested pseudo-class selectors exhaust the Python call stack（中危）。原来记在"已知但不在扫描范围内的"：扫描只按跑扫描的那个 Python 读锁文件，看不到这一行；2026-12-06 起锁文件的每个分支都扫描，它进了这张表。在这些 Python 版本上装 `[inspect]` 的，建议升级到 3.11.5 以上 | 2027-03-06 |

