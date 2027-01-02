# 第三方组件登记表

> 框架引入的每一个第三方组件都登记在这里，并且已经过准入审查（准入规则见 [`docs/design/decisions/15`](../design/decisions/15-第三方组件安全准入与漏洞扫描.md) §3）。
>
> **这张表由 CI 核对**（`scripts/check_components.py`）：凡是 `setup.cfg`、`setup.py`、`requirements/*.in` 里声明的依赖，或 `.github/workflows/` 里引用的动作，都必须在表中出现，并且版本写法要完全一致；表里多出来、实际已不再使用的条目也会被拦下。不在表里的组件无法合入。
>
> 漏洞状态不写在这里，见每日自动更新的 [安全报告](report.md)。

## 运行时依赖

用户执行 `pip install intellipandora` 时会装上这些。

| 组件 | 类别 | 版本范围 | 用途 | 许可证 | 运行期行为 | 审查日期 |
|---|---|---|---|---|---|---|
| requests | runtime | >=2.31,<3 | HTTP 客户端 | Apache-2.0 | 对用例里配置的地址发请求 | 2026-11-05 |
| urllib3 | runtime | >=2.0,<3 | 传输层：重试、连接池 | MIT | 同上 | 2026-11-05 |
| PyYAML | runtime | >=6.0,<7 | 读取配置文件 | MIT | 仅用 `safe_load` | 2026-11-05 |
| pluggy | runtime | >=1.3,<2 | 插件机制 | MIT | 无 | 2026-11-05 |
| Jinja2 | runtime | >=3.1,<4 | 渲染 HTML 报告 | BSD-3-Clause | 开启自动转义 | 2026-11-05 |
| jsonschema | runtime | >=4.20,<5 | 响应结构校验 | MIT | 无 | 2026-11-05 |
| pytest | runtime | >=7.4,<10 | 用例运行器 | MIT | 运行用例 | 2026-11-05 |

## 可选安装组

只有显式安装 `intellipandora[<组名>]` 时才会装上。

| 组件 | 类别 | 版本范围 | 用途 | 许可证 | 运行期行为 | 审查日期 |
|---|---|---|---|---|---|---|
| anthropic | extra:ai | >=2.1,<3 | 可选的 LLM 失败归因 | MIT | 调用 Anthropic API；默认关闭，有调用上限。2.x 已核对框架用到的接口（`Anthropic()`、`messages.create`、`TextBlock.text`）未变 | 2026-11-05 |
| mcp | extra:mcp | >=2.0,<3 | 作为 agent 的 MCP 服务端；作为客户端测试 MCP 服务（`core/mcptest.py`，决策 23） | MIT | 通过 stdio 与 agent 通信；作为客户端时启动用例指定的命令，或连接用例指定的 URL | 2026-11-05 |
| pytest-xdist | extra:parallel | >=3.8,<4 | `--workers` 多进程并行 | MIT | 启动 N 个本机子进程运行用例，经 stdin/stdout 管道通信（execnet），不联网。pytest-dev 组织维护；锁定的 3.9.0 发布于 2026-12-11 | 2026-12-27 |
| pytest-timeout | extra:parallel | >=2.4,<3 | `--timeout` 单条用例超时 | MIT | 用信号或看门狗线程中断超时用例。pytest-dev 组织维护；2.4.0 发布于 2025-05，超过 12 个月无新版，理由同 pytest-xdist | 2026-11-05 |
| playwright | extra:web | >=1.64,<2 | Web 自动化驱动 | Apache-2.0 | **运行时下载浏览器**（`python -m playwright install chromium`），默认从 `cdn.playwright.dev` 下载（1.65 起；之前是微软 CDN），可用 `PLAYWRIGHT_DOWNLOAD_HOST` 指向内部镜像；浏览器版本由 Playwright 版本锁定（1.65.2 → Chromium 1255，即 Chrome for Testing 159；Firefox 1572）。也可以用 `--browser-channel chrome` 改用系统 Chrome。驱动是随包附带的 Node 进程，经管道通信。依赖只剩 greenlet（1.65 去掉了 pyee）。2026-12-05 锁文件从 1.64.0 升到 1.65.2（2026-11-14，满 14 天；1.65.3 未满）：有 PyPI 来源证明（microsoft/playwright-python 的 publish.yml），各平台都有 wheel | 2026-12-05 |
| pytest-playwright | extra:web | >=0.10,<0.11 | `page` / `browser` fixture、失败截图与 trace | Apache-2.0 | 每次会话开始时清空 `--output` 目录（框架为每次运行单独指定一个）。还是 0.x，锁到一个次版本，并有集成测试检查我们依赖的 fixture 和选项。传递依赖 text-unidecode 为 Artistic / GPL 双许可，按 Artistic 使用，见 `scripts/check_components.py` 的 REVIEWED_LICENSES | 2026-11-05 |
| pillow | extra:visual | >=13,<14 | 读写图片、遮罩、差异图 | MIT-CMU | 只解码测试自己产生的截图和仓库里的基准图。**图像解析历史上漏洞多**（`15` §7），每日扫描重点关注。2026-12-06 下限从 12 提到 13：12.3.0（原来 Python 3.10 上的版本）有 62 条已知漏洞（5 条严重、24 条高危），只在 13.0.0 修复，13 要求 Python ≥ 3.11——这是框架停止支持 3.10 的原因之一。原来的扫描只按 3.12 读锁文件，看不到 3.10 那一行 | 2026-12-06 |
| pixelmatch | extra:visual | >=0.4,<0.5 | 逐像素比对：抗锯齿识别、YIQ 色差 | ISC | 纯 Python，无依赖，不联网。整图比对约 0.7 秒（1280×720），只在差异包围盒上运行，局部变化时为毫秒级，计数与整图一致（有测试） | 2026-11-05 |
| inspect-ai | extra:inspect | >=0.3.283,<0.4 | agent 评测的 Inspect 路径：读 Inspect 日志（`read_eval_log`），把评分器包成 Inspect 的 scorer | MIT | 框架只调用它的日志读取和评分器注册，不启动它的运行器。用户自己用它跑评测时，它会调用模型 API、在 Docker / K8s 里建沙箱、往 `./logs` 写日志、可启动本机 Web 服务（`inspect view`）。英国 AI Security Institute 维护，几乎每周发布；0.3.287 未满 14 天，选 0.3.283（2026-10-21）。要求 Python ≥ 3.11（框架自 2026-12-06 起也是）。传递依赖约 60 个（boto3、aiobotocore、s3fs、fastapi、uvicorn、textual、numpy、tiktoken 等，用于云存储日志、查看器和分词），只在 Python ≥ 3.11 上装；许可证均在白名单内，agent-client-protocol 的元数据未写许可证，wheel 里的 LICENSE 是 Apache-2.0，见 `scripts/check_components.py` 的 LICENSE_OVERRIDES。pip-audit 无已知漏洞（2026-11-06）。间接依赖 semver 按安全修复例外取 3.1.3（2026-11-26 发布，未满 14 天）：更早的版本有 GHSA-3qgw-g8j9-rcg4（CVE-2026-140095，高危，`bump_build()` 的正则在超长构建标识上回溯失控）；例外只对这一个包放宽截止时间（`scripts/update_locks.py` 的 `PYTHON_SECURITY_CUTOFF`），截到 3.2.0 发布之前，只取修复 | 2026-11-06 |
| numpy | extra:stats | >=2.4,<3 | agent 评测统计的成批重采样（`core/eval/batch.py`，决策 29 §3.1）：结果和不装时逐位相同，快几倍 | BSD-3-Clause | 只用到 MT19937 位生成器和数组运算（旧版 `RandomState.random_sample` 自 B4 起不再使用，决策 31）；不读写文件（不用 `np.load`，历史上的 pickle 反序列化问题 CVE-2019-6446 与此无关），不联网。NumPy 项目维护（NumFOCUS 资助，核心维护者十余人），发布规律、有安全公告流程。Linux wheel 自带 OpenBLAS、LAPACK（BSD-3）和 libgfortran、libquadmath（GPL-3.0-or-later WITH GCC-exception-3.1，运行时库例外，允许不受限地链接使用；框架不分发 numpy，由用户安装）。早前已作为 inspect-ai 的间接依赖在锁文件里，锁定 2.4.6（2026-05-18，Python 3.11）和 2.5.4（2026-10-10，Python ≥ 3.12）。pip-audit 无已知漏洞（2026-12-11） | 2026-12-11 |
| uiautomator2 | extra:android | >=3.7.1,<4 | Android 自动化（`core/android.py`，决策 14 §5 M5）：用例直接拿它的 `Device` | MIT | **往被测设备上装东西**：wheel 里带了 `u2.jar`（设备端的 UiAutomator 服务）和 `app-uiautomator.apk`，连接时经 adb 推到设备上运行，输入法 APK 只在需要时装；之后经 adb 转发的本机端口（`127.0.0.1`）和设备端服务通信。只有调用方给出 URL 时才联网（`app_install(url)`、图片模板）——框架只传本地路径。openatx 维护，3.7.1 发布于 2026-10-23。传递依赖：adbutils 2.12.0（MIT，**manylinux wheel 里自带一个 `adb` 可执行文件**，也会用 PATH 里的 adb；它的命令行能下载额外的二进制，框架不用）、lxml 6.1.3（BSD-3-Clause，解析控件树的 XPath）、retry2 0.9.5（Apache-2.0，2023-01 之后没有新版，代码只是一个重试装饰器，按此登记）、decorator 5.3.1（BSD-2-Clause）、deprecation 2.1.0（Apache-2.0），以及已登记的 requests、Pillow、click。pip-audit 无已知漏洞（2026-11-07）。**3.9 起设备端换成了 `u2.apk`**（推到 `/data/local/tmp`，用 `app_process` 运行，不安装），不再带 `u2.jar` 和 `app-uiautomator.apk`。2027-01-02 评估 3.14.1：框架改写的内部接口都还在，Android 的单元测试在 3.14.1 和 3.17.0 上通过；但设备端程序换了，没有模拟器可以验证，锁定版本仍是 3.7.1，等 CI 恢复、在模拟器上跑过再升 | 2027-01-02 |
| selenium | extra:android | >=4.51.0,<5 | Android 的 App 内 H5（`core/android.py` 的 `android_webview`，决策 14 M5d）：用例拿到的是它的 Chrome 驱动，经用户提供的 chromedriver 接上 App 里的 WebView | Apache-2.0 | 原本是 Appium-Python-Client 的间接依赖（iOS），版本不变，已在两份 CI 锁文件里、每天扫描。**wheel 里带 Selenium Manager**（Rust 写的可执行文件），在没给驱动路径时会自己下载浏览器和驱动：框架总是把 `android.chromedriver` 显式传给 `Service(executable_path=...)`，所以它不会运行；没配路径就报错，不去下载。chromedriver 经 adb 转发的本机端口连设备上 WebView 的调试接口，不往设备上装东西。传递依赖 trio、trio-websocket、wsproto、outcome、sortedcontainers、websocket-client、PySocks 同上一行 | 2026-11-28 |
| Appium-Python-Client | extra:ios | >=6.1.5,<7 | iOS 自动化（`core/ios.py`，决策 14 §6 M6）的客户端：经 W3C WebDriver 协议驱动用户在 Mac 上运行的 Appium 服务（XCUITest 驱动） | Apache-2.0 | 连用例指定的 Appium 服务地址（默认本机 `127.0.0.1:4723`），不起服务、不往设备上装东西——往设备上装 WebDriverAgent 的是 Appium 的 XCUITest 驱动（见"iOS 验收作业专用"）。带来 selenium（Apache-2.0）及其 trio、trio-websocket、wsproto、outcome、sortedcontainers、websocket-client、PySocks，许可证均在白名单内；pip-audit 无已知漏洞。6.1.5 发布于 2026-11-06（满 14 天）；Android 对比作业（`requirements/bench.in`）钉同一版本，原来的 6.0.8 一并升级。2027-01-02 锁定版本升到 6.7.10（2026-12-18 发布，依赖和许可证不变，无已知漏洞；逐个文件对比过：没有新增联网或起进程的地方；错误应答不是 W3C 格式时现在会抛异常，原来被忽略）；没有在 Mac 上建过会话，等 CI 恢复 | 2027-01-02 |
| confluent-kafka | extra:kafka | >=2.16.0,<3 | Kafka 消息（`core/kafka.py`，决策 14 D6b）：用例直接用它的 Producer / Consumer，框架只在子类里记录证据、带链路、让送不出去的消息抛异常 | Apache-2.0 | 编译好的 C 扩展，librdkafka（含 OpenSSL、zstd、lz4 等）静态编进 wheel，不从系统加载。连接用例配置的 broker；不带 Schema Registry 等可选组（`schemaregistry`、`avro` 不装）。依赖只有 typing-extensions（3.10 上，已在锁里）。2.16.1（2026-10-28）未满 14 天，它只改了 Schema Registry 客户端要求的 certifi 版本，框架不用 Schema Registry，选 2.16.0（2026-10-07）；准入时 OSV 上没有已知漏洞。测试用 librdkafka 自带的 mock 集群（`test.mock.num.brokers`），不联网 | 2026-11-08 |
| grpcio | extra:grpc | >=1.84.1,<2 | gRPC 调用（`core/rpc.py`，决策 14 D6）：用例直接用 grpcio 的通道和存根，框架只装一个拦截器记录证据 | Apache-2.0 | 编译好的 C 扩展（BoringSSL、c-ares、zlib 都静态编进 wheel，不从系统加载）。框架只建客户端通道、装拦截器，不起服务端；连接用例自己指定的地址。依赖只有 typing-extensions（已在锁里）。最新的 1.85.x、1.84.2 以及 11 月初给 1.78–1.83 各线发的补丁版都未满 14 天，选 1.84.1（2026-10-22）；准入时 OSV 上 1.84 线没有已知漏洞，那批补丁版若带出公告，每日扫描会报出来。2026-12-05 锁文件升到 1.85.3（2026-11-18，满 14 天；1.85.4、1.86.0 未满）：各平台 60 个 wheel；grpcio 一直没有 PyPI 来源证明（1.84.1 也没有） | 2026-12-05 |
| httpretty | extra:test | >=1.1,<2 | 测试里模拟 HTTP 响应 | MIT | 只在测试中替换 socket | 2026-11-05 |
| protobuf | extra:test | >=7.36.2,<8 | 测试 `core/rpc.py` 时把真实的 protobuf 消息渲染成 JSON | BSD-3-Clause | 只在测试中使用：框架本身不依赖它（`rpc.render()` 按需导入，用例生成的存根自带 protobuf）。纯 Python 加 upb C 扩展，无依赖。7.37.0rc1 是预发布，选 7.36.2（2026-09-17）；准入时 OSV 上 7.36 线没有已知漏洞 | 2026-11-08 |

## 构建与工具链

只在 CI 和维护者本地使用，不会安装到用户环境。版本由 `requirements/*.txt` 锁定并附哈希。

| 组件 | 类别 | 版本范围 | 用途 | 许可证 | 运行期行为 | 审查日期 |
|---|---|---|---|---|---|---|
| setuptools | build | >=84.1,<85 | 构建后端 | MIT | 构建期执行 `setup.py` | 2026-11-05 |
| wheel | build | >=0.45,<1 | 构建 wheel | MIT | 无 | 2026-11-05 |
| pip-audit | tool | ==2.10.1 | 依赖漏洞扫描 | Apache-2.0 | 查询 PyPI / OSV 漏洞库 | 2026-11-05 |
| bandit | tool | ==1.9.4 | 自身代码的静态安全扫描 | Apache-2.0 | 只读源码 | 2026-11-05 |
| cyclonedx-bom | tool | ==7.5.0 | 生成 SBOM | Apache-2.0 | 只读环境元数据 | 2026-11-05 |
| build | tool | ==1.6.1 | 构建前端 | MIT | 在隔离环境中构建 | 2026-11-05 |
| uv | tool | ==0.13.9 | 生成带哈希的锁文件 | MIT OR Apache-2.0 | 解析依赖时访问 PyPI。2026-12-05 从 0.13.5 升到 0.13.9（2026-11-17，满 14 天；0.13.10 起未满）；没有 PyPI 来源证明，0.13.5 也没有 | 2026-12-05 |
| mutmut | tool | ==3.8.1 | 变异测试（`scripts/mutation.py`），检验测试能否发现被改坏的实现 | BSD-3-Clause | 在临时副本里改写源码并运行测试；不联网。依赖 textual、libcst 等，许可证均在白名单内。2026-12-05 从 3.8.0 升到 3.8.1（2026-10-28；3.9.0 未满 14 天），依赖没有变化；没有 PyPI 来源证明，3.8.0 也没有 | 2026-12-05 |

## 外部工具

不是 Python 依赖，不随包分发、不由 pip 安装；框架作为子进程调用它们。按 `15` §3 同样准入：钉住版本和文件的 SHA-256，框架在每次运行前核对，不一致就拒绝运行。

| 组件 | 用途 | 版本 | 来源 | SHA-256 | 许可证 | 运行期行为 | 审查日期 |
|---|---|---|---|---|---|---|---|
| elle-cli | 一致性检查（`core/consistency.py`，决策 18 D3）：Knossos 判线性一致，Elle 判事务隔离异常，Jepsen 的 counter / set / bank 检查器 | 0.1.11（2026-09-01 构建） | GitHub release `elle-cli-bin-0.1.11.zip`（zip 的 SHA-256 `9d3c72eaf3ccc4d0c7dc1da710264dee01f03af58c9fa177fec3f78ff5af1779`） | jar：`85c39a6247509075bf21762d4c8ed3a2cb3d2c9b2c169cb2c80dde25fa760388` | EPL-1.0 或更新版本（Elle、Knossos、Jepsen 同为 EPL-1.0）。**不在白名单内，经单独评审接受**（决策 18 §7）：作为外部工具调用，不分发、不链接，框架代码与它之间只有命令行和文件 | 需要 Java 21+。读一个历史文件，向标准输出写结论，不联网；`--directory` 未使用，不写图。发布流程带 `overwrite: true`，同名文件可能被替换，所以核对哈希而不是只看版本号 | 2026-11-06 |
| Android 模拟器 + 系统镜像（`system-images;android-34;google_apis;x86_64`） | CI 的 `android` 作业里运行 Android 验收用例（`test/testandroid/test_on_emulator.py`） | 由 android-emulator-runner 按 API 34 取当时的最新修订 | Google 的 Android SDK 仓库（`dl.google.com`），经 sdkmanager | —（sdkmanager 按仓库清单里的校验和核对下载内容；修订号由 Google 发布，不钉哈希） | Android SDK License（只在 CI 里使用，不分发、不链接）。**不在白名单内，经单独评审接受**：这是使用 Android 模拟器的唯一途径 | 只在 CI 的 runner 上运行，跑完即销毁；被测的是镜像自带的"设置"App，不下载第三方 APK | 2026-11-07 |
| chromedriver（用户提供） | Android 的 App 内 H5（`core/android.py` 的 `android_webview`，决策 14 M5d）：Selenium 经它接上 App 里的 WebView | 用户按设备上 WebView 的版本选，写在 `android.chromedriver` | 用户自己从 Chrome for Testing 下载，框架不下载、不分发 | —（用户的文件，框架只接收路径） | BSD-3-Clause（Chromium） | 由 Selenium 在本机启动，监听本机端口；经 adb 转发连上设备上 WebView 的调试接口，不往设备上装东西。框架总是显式传路径，所以 Selenium Manager 不会下载驱动。CI 的模拟器验收（`test/testandroid/on_emulator.sh`）读出系统镜像里 WebView 的版本，只下载 `test/testandroid/chromedriver.py` 里为这个大版本固定的版本（Chrome for Testing；115 之前取自旧的下载站），sha256 对上才解压；镜像换了没固定的大版本，作业失败并写出要固定的版本 | 2026-11-28 |
| Xcode + iOS 模拟器（macOS runner 镜像自带） | `iOS acceptance` 工作流（`.github/workflows/ios.yml`）里运行 iOS 验收用例（`test/testios/test_on_simulator.py`）；XCUITest 驱动用 xcodebuild 编译 WebDriverAgent | 由 GitHub 的 `macos-15` runner 镜像决定，作业里打印 `xcodebuild -version` 和所用模拟器 | GitHub Actions 的 macOS runner 镜像，作业不另外下载 | —（runner 镜像由 GitHub 维护，不钉哈希） | Xcode 与模拟器的 Apple 许可（只在 CI 里使用，不分发、不链接）。**不在白名单内，经单独评审接受**：这是在 CI 上运行 iOS 模拟器的唯一途径 | 只在 runner 上运行，跑完即销毁；被测的是模拟器自带的"设置"App，不下载、不编译第三方 App。WebDriverAgent 由 XCUITest 驱动包里的源码在 runner 上编译，装进模拟器 | 2026-11-24 |
| kind | CI 的 `chaos-mesh` 作业里起一个单节点 K8s 集群（Chaos Mesh 后端的验收，`test/testfaults/kind/setup.sh`） | v0.33.0（2026-08-26） | 从源码构建：`go install sigs.k8s.io/kind@v0.33.0`，经 Go 模块代理下载，`go` 按公共校验和数据库（sum.golang.org）核对模块及其依赖；装好后再核对二进制里记的模块哈希 | 模块哈希 `h1:AjvDv3vOygb/VKLVQW87lfktIBzkxR8Ump9DjxC8+Lk=`（`go version -m` 核对，不一致就停） | Apache-2.0 | 在 runner 上用 Docker 起一个容器当 K8s 节点（镜像见"测试用容器镜像"），只在这个作业里，作业结束随 runner 销毁 | 2026-11-07 |
| Chaos Mesh（Helm chart） | Chaos Mesh 后端（`core/chaosmesh.py`，决策 18 D4b）的验收集群里装 Chaos Mesh；框架本身只调用 `kubectl`，不装它 | chart 2.8.6（2026-10-21；2.8.7、2.8.8 未满 14 天） | `https://charts.chaos-mesh.org/chaos-mesh-2.8.6.tgz`，PingCAP / CNCF 项目 | `1a3947427e1fab911372f869a70badc495a88b4d7a86f19a16b4c957b13859b1`（与 chart 索引公布的一致，`sha256sum -c` 核对） | Apache-2.0 | 只装控制器和 chaos-daemon（不装 dashboard、DNS 服务），镜像按摘要钉住。**chaos-daemon 以特权容器运行，用宿主机的 PID 命名空间**，要进入被注入 Pod 的网络命名空间改 tc / iptables——所以只装在作业自己的一次性 kind 集群里。用户在自己的集群里用这个后端时，Chaos Mesh 由他们自己装 | 2026-11-07 |
| kubectl | Chaos Mesh 后端经它创建、查询、删除 Chaos 对象 | 用户环境里的（CI 用 runner 镜像自带的） | 用户自己安装的系统工具；框架不下载、不分发 | —（系统工具，不钉哈希） | Apache-2.0 | 框架每次调用都带上配置里写明的 `--context`；没写 context 就拒绝注入，**从不使用 kubectl 当前的 context**，免得指着生产集群的 kubectl 被误用。只建、查、删带 `app.kubernetes.io/managed-by=ipandora` 标签、名字以 `ipandora-` 开头的 Chaos 对象 | 2026-11-07 |
| Docker Engine + Docker Compose | 依赖环境编排（`core/stack.py`，决策 19 D5）：`up --wait`、`port`、`logs`、`down -v` | Compose ≥ 2.20（`--wait-timeout`），运行时检查 | 用户自己安装的系统工具；框架不下载、不分发 | —（系统工具，版本由用户环境决定，不钉哈希） | Apache-2.0 | 框架只用完整路径调用 `docker compose`，参数为列表、不经 shell，只操作自己创建的 `ipandora-<主机>-<进程>-` 项目；清理只删本机已不存在的进程留下的项目。容器里运行什么由用户的 compose 文件决定 | 2026-11-06 |
| axe-core | 无障碍检查（`core/a11y.py`，决策 28）：在用例的 Playwright 页面里按 WCAG 规则检查 | 4.14.1（2026-11-16，满 14 天） | **随包分发**：`src/ipandora/conf/static/vendor/axe-core/axe.min.js`，取自 npm 的 `axe-core@4.14.1`，未修改；同目录带它的 `LICENSE` 和 `LICENSE-3RD-PARTY.txt`。下载时按 npm 公布的 sha512 校验，并与 Deque 随包发布的 `sri-history.json` 核对一致；Deque 组织维护，4 名维护者；没有依赖 | axe.min.js：`29348999450cdf2849a8e70b7912fc2da85a849da39c0d0d5394f51d4a9ed95c`（框架每次使用前核对，不一致就拒绝运行；测试也核对） | MPL-2.0（白名单内）。文件级的著作权许可：原样分发、附带许可证文本即可，框架代码不受影响。文件里打包的第三方代码（colorjs.io、core-js-pure 等）为 MIT，见 `LICENSE-3RD-PARTY.txt` | 只在调用 `a11y.scan()` 时经 Playwright 的调试通道放进被测页面运行，不联网、不下载、不写文件；读页面的 DOM 和计算样式，结果交回框架。准入时 OSV 上 4.14.1 没有已知漏洞。它不在任何锁文件里，每日扫描看不到它：升级时按这一行重新准入，改 `core/a11y.py` 的版本和哈希 | 2026-12-06 |

CI 的作业切到自托管 runner 时（[自托管 runner](../dev/self-hosted-runner.md)），上表里"runner 镜像自带""随 runner 销毁"的工具——Docker、kubectl、kind 用的 Go、Android SDK——改由那台机器的管理者安装和清理，版本由那台机器决定，升级前按 `15` §3 看一遍。`release.yml` 和有写权限的作业不切。

## Android 对比作业专用

只有 `.github/workflows/android-bench.yml`（M5c：uiautomator2 与 Appium 的实测对比，`scripts/bench_android.py`）安装，不随框架分发，测试作业也不装。Python 部分锁在 `requirements/bench.txt`（带哈希），npm 部分锁在 `bench/android/package-lock.json`（每个包带 sha512，来源限 npm 官方仓库，`npm ci --omit=optional --ignore-scripts` 安装，不执行安装脚本）。两者都进每日安全扫描。

| 组件 | 类别 | 版本范围 | 用途 | 许可证 | 运行期行为 | 审查日期 |
|---|---|---|---|---|---|---|
| appium | npm | 4.1.0 | Appium 服务端（Node.js），Android 对比作业（`bench/android`）和 iOS 验收作业（`bench/ios`）里只监听 `127.0.0.1` | Apache-2.0 | 接收 WebDriver 请求，转给驱动；不装插件。Android 对比作业不开 `--allow-insecure`；iOS 验收作业只开 `xcuitest:perf_record` 一项（2026-12-03，决策 20 二期）：让 XCUITest 驱动在这台 Mac 上为模拟器运行 `xcrun xctrace record`，录 App 的性能（`core/perf_ios.py`），服务仍只监听 `127.0.0.1`，其他不安全特性一律不开。**2026-12-26 从 4.0.1 升到 4.1.0**（12-09 发布，已满 14 天）：同批的 `@appium/support` 8.0.3 换掉了 archiver，改用 yazl 3.3.1（MIT），minimatch 经 archiver → readdir-glob 进来的那条链没有了，[例外](exceptions.md)里的两条中危（GHSA-g3hv-75wg-m249、GHSA-c859-jr93-m5j4）随之删除；锁文件从 364 个要装的包减到 280 个。新进来的包：`@appium/strongbox`、`@bufbuild/protobuf`、`env-paths`、`is-safe-filename`、`yazl`，许可证都在白名单内。没有模拟器，只在本地确认了服务端能启动并认出驱动，建会话要等 CI 的作业。以下是上一次的记录。4.0.1 发布未满 14 天（2026-11-23），按安全修复例外采用：4.0.0 把 ws 精确锁在 8.22.0（GHSA-37g9-w4hg-h9qr，高危，2026-12-01 公告），4.0.1 换成修复版 8.23.0。为此两个 npm 项目的锁文件截止时间放到 2026-11-24（`scripts/update_locks.py` 的 `NPM_SECURITY_CUTOFF`），因此进来的未满 14 天的包共 12 个：appium 4.0.1 及同批发布的 @appium/base-driver 11.0.1、base-plugin 4.0.1、docutils 4.0.1、http-server 1.0.1、support 8.0.1，asyncbox 7.1.0、bare-fs 4.8.7、brace-expansion 5.1.0、object-inspect 1.14.0、plist 5.1.2、tar-stream 3.3.0。UiAutomator2 驱动发布包里打包的那份 ws 8.22.0 当时改不了，登记过例外。2026-12-01 从 3.9.0 升到 4.0.0：3.x 的最后一版仍带 glob 13.0.6（GHSA-3g3m-2fjr-6pw4、GHSA-qxr8-q827-836c），4.x 的 `@appium/support` 8 不再依赖 glob。要求 Node ^22.22.2 或 ^24.15.0（两个 runner 都满足）；只讲 W3C；默认日志级别改为 info，iOS 验收作业的启动命令加 `--log-level debug` 保持原有的诊断信息。新进来的包：`@appium/http-server`、`@isaacs/nonrecursive-glob-match`、`picomatch`、`yocto-spinner`、`yoctocolors`、`undici-types` 和 Appium 4 的类型声明包 `@types/*`，许可证都在白名单内。sharp 的预编译 libvips（LGPL-3.0）是可选依赖，`--omit=optional` 不装。剩下的 minimatch（两条中危，在 `@appium/support → archiver → readdir-glob` 的链上）当时登记过例外 | 2026-12-26 |
| appium-uiautomator2-driver | npm | 10.8.2 | Appium 的 Android 驱动 | Apache-2.0 | **往被测设备上装东西**：包里带 `appium-uiautomator2-server` 的两个 APK（设备端的 UiAutomator2 服务及其测试包）和 `io.appium.settings`，建会话时经 adb 装到设备上；之后经 adb 转发的本机端口和它们通信。**2026-12-26 从 9.2.2 升到 10.8.2**（12-11 发布，满 14 天的最新版）：它打包的 ws 从 8.22.0 变成 8.23.1，修复 GHSA-37g9-w4hg-h9qr（高危），[例外](exceptions.md)里那一条删除；9.x 各版打包的都是 8.22.0，只能升大版本。10.0.0 唯一的不兼容：ChromeDriver 和 Edge 的 WebDriver 运行前按 SHA-256 白名单校验，不在名单里的拒绝运行；对比作业只比原生界面，不用 ChromeDriver（App 内 H5 的验收走 Selenium，不经 Appium）。锁文件共 280 个要安装的包（另 31 个可选包不装） | 2026-12-26 |

## iOS 验收作业专用

只有 CI 的 iOS 验收作业（M6，macOS runner 上的模拟器）安装，不随框架分发，用户也不从这里装：用户在自己的 Mac 上按 Appium 的文档装服务端和驱动。npm 部分锁在 `bench/ios/package-lock.json`（每个包带 sha512，来源限 npm 官方仓库，`npm ci --omit=optional --ignore-scripts` 安装，不执行安装脚本），进每日安全扫描。服务端 appium 与 Android 对比作业共用，登记在上一节。

| 组件 | 类别 | 版本范围 | 用途 | 许可证 | 运行期行为 | 审查日期 |
|---|---|---|---|---|---|---|
| appium-xcuitest-driver | npm | 13.9.4 | Appium 的 iOS 驱动（XCUITest） | Apache-2.0 | **往被测设备上装东西**：包里带 WebDriverAgent 的 Xcode 工程（`appium-webdriveragent` 17.2.1），建会话时在 Mac 上用 xcodebuild 编译成测试包，装到模拟器或设备上运行，之后经本机端口和它通信；模拟器经 `xcrun simctl` 控制。真机需要签名，验收作业只用模拟器。**2026-12-26 从 13.8.6 升到 13.9.4**（12-11 发布，满 14 天的最新版）：和 appium 4.1.0 用同一批 `@appium/support` 8.0.3，锁文件里不再有 minimatch 10.2.6；WebDriverAgent 17.2.1 → 17.2.3，remotexpc 6.2.0 → 6.2.4，新进来的只有 yazl，锁文件从 391 个要装的包减到 317 个。**2026-12-19 从 13.5.0 升到 13.8.6**：13.8.6 在 2026-12-04 发布，是满 14 天的最新版（下一版 13.9.0 在 2026-12-09 发布）。升级是为了它打包的 minimatch：真机用的 `appium-ios-remotexpc`（6.2.0）随驱动打包（`bundleDependencies`，锁文件里记为 `inBundle`），带的 minimatch 从 11.0.9 变成 11.0.10，修复 GHSA-3924-r96c-gp9w，[例外](exceptions.md)里那一条删除。同批更新的都是驱动自己打包的依赖（`@appium/base-driver` 11.0.2、`@appium/support` 8.0.2、`appium-ios-simulator` 11.3.1、`appium-remote-debugger` 19.1.39、`axios` 1.22.0、`ws` 8.23.1 等，共 56 个版本变化）和可选的 sharp 0.35.6（不装）；没有新进来的包，去掉 9 个（驱动内部重复的 `asyncbox`、`p-limit`、`teen_process` 等）。真机用的两个包（`appium-ios-remotexpc` 和**原生扩展** `appium-ios-tuntap` 3.1.2，建 TUN/TAP 虚拟网卡给 iOS 17 以上真机的隧道用，包里带各平台的预编译 `.node` 和 Windows 的 wintun.dll）照旧：以 `npm ci --ignore-scripts` 安装，安装脚本不执行；驱动按需加载 remotexpc，会话给了 udid 时在 macOS 上先查模拟器、不查真机，所以验收作业不加载这两个包。可选依赖 `@appium/media-proxy`（1.2.0，把设备的屏幕流转码成 H.264 / MJPEG 的**原生扩展**，带 FFmpeg 动态库，FFmpeg 部分是 LGPL-2.1，有安装脚本）和 `sharp` 一样以 `npm ci --omit=optional --ignore-scripts` 不装，许可证检查和 `npm audit` 也只看会装的包；哪天要装，先单独准入（LGPL 的动态库要人工审查）。锁文件共 317 个要安装的包（另 32 个可选包不装），许可证全部在白名单内或已有人工审查 | 2026-12-26 |

## 测试用容器镜像

只在本仓库的测试和 CI 里拉取（`test/teststack/compose/`、`test/testfaults/kind/`），不随包分发。按摘要（digest）钉住，标签被改指向也拉不到别的内容；测试核对这里登记的摘要与 compose 文件一致。

| 镜像 | 用途 | 版本 | 来源 | 摘要 | 许可证 | 运行期行为 | 审查日期 |
|---|---|---|---|---|---|---|---|
| busybox | 依赖环境测试里的 HTTP 服务（`httpd`）、健康检查（`wget`） | 1.37.0（2024-09-26 构建） | Docker 官方镜像，经 `mirror.gcr.io/library/busybox` 拉取（Docker Hub 匿名拉取限流） | `sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec` | GPL-2.0。**不在白名单内，经单独评审接受**：只在本仓库的测试里作为容器运行，不链接、不随包分发；几乎所有基础镜像都带 GPL 的用户态工具 | 容器内运行测试自己的命令，只监听容器端口，由 Docker 随机映射到本机 | 2026-11-06 |
| kindest/node | `chaos-mesh` 作业的 kind 集群节点 | v1.37.0（kind v0.33.0 默认用的那个） | `kindest/node`，kind 官方（kubernetes-sigs） | `sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5`（写在 kind v0.33.0 的源码里，随上面核对过的 kind 一起钉住） | Apache-2.0（Kubernetes、containerd 等）；基础镜像里的系统工具有 GPL 的，**不在白名单内，经单独评审接受**：只在一次性的 CI 集群里运行，不分发、不链接 | K8s 控制面和 containerd，跑在 runner 的 Docker 里 | 2026-11-07 |
| chaos-mesh/chaos-mesh | Chaos Mesh 控制器 | v2.8.6 | `ghcr.io/chaos-mesh/chaos-mesh`，官方 | `sha256:ccdb92ca6d8e0f477cc87f86925442b65956be21a5118fadbd28e19836e8ce04`（多架构索引） | Apache-2.0；基础镜像同上，经单独评审接受 | 监听 Chaos 对象，调度 chaos-daemon 注入、恢复 | 2026-11-07 |
| chaos-mesh/chaos-daemon | Chaos Mesh 在每个节点上的执行者 | v2.8.6 | `ghcr.io/chaos-mesh/chaos-daemon`，官方 | `sha256:5e735d875fe7cdfbb7366d7826ab67d39a36c4ba26632cc928207abab7e5257d`（多架构索引） | Apache-2.0；基础镜像带 iptables、iproute2（GPL），经单独评审接受 | **特权容器、宿主机 PID 命名空间**：进入目标 Pod 的网络命名空间设 tc netem、iptables，暂停或替换容器。**也是 netem 后端（`core/netem.py`）默认的辅助镜像**：只用它里面的 `tc`（`--entrypoint tc`），以 `NET_ADMIN` 加入目标容器的网络命名空间，不是特权容器；CI 的 `netem` 作业里在 runner 的 Docker 上运行 | 2026-11-07 |
| apache/kafka | CI 的 `kafka` 作业里的真实 broker（`test/testkafka/test_kafka_on_docker.py`） | 4.3.2（2026-10-20；4.4.0 是功能版本，选补丁线） | Docker Hub `apache/kafka`，Apache Kafka 项目官方 | `sha256:852a0d49fc4e656b022e7f23785411802c9a088c78a7c5e39f33969de9c227a7`（多架构索引） | Apache-2.0；基础镜像里的系统工具有 GPL 的，经单独评审接受：只在 CI 的 runner 上作为容器运行，不分发、不链接 | 单节点 KRaft，只映射到本机 9092；作业结束随 runner 销毁 | 2026-11-08 |
| toxiproxy | 依赖环境测试里的真实 Toxiproxy（D4 故障注入经它作用于服务） | 2.12.0（2025-03-18 构建） | `ghcr.io/shopify/toxiproxy`，Shopify 官方 | `sha256:9378ed52a28bc50edc1350f936f518f31fa95f0d15917d6eb40b8e376d1a214e` | MIT | 转发 TCP；HTTP 管理接口只映射到本机随机端口 | 2026-11-06 |
| gitea/gitea（rootless） | 示例 `examples/gitea` 里的被测服务。只在运行示例时由使用者拉取，框架自己的测试和 CI 不拉 | 28.5.0（2026-12-17） | Docker Hub `gitea/gitea`，Gitea 项目官方 | `sha256:90653821ae0010ec43d8cc186521dc4a967f24c48b28cece3200468e5409da06`（多架构索引） | MIT；基础镜像 Alpine 3.24 的系统包有 GPL / LGPL，不分发 | 以非 root 运行（uid 1000）；只映射到 127.0.0.1；`OFFLINE_MODE` 打开，不访问外网；数据随环境删除。发布 10 天，未满 14 天冷却期，按"冷静期与已知漏洞冲突时取修复"采用：上一版 28.4.0 缺 22 处安全修复。OSV 核对 71 个系统包，没有已知漏洞；Gitea 自身列出的 3 条（GO-2025-4261、GO-2026-6080、GO-2026-6433）都已在更早的版本修复，数据库没有写修复版本 | 2026-12-27 |

## CI 动作

固定到提交 SHA，不用可被改指向的标签。选定版本均已发布满 14 天。

| 组件 | 类别 | 版本范围 | 用途 | 许可证 | 运行期行为 | 审查日期 |
|---|---|---|---|---|---|---|
| actions/checkout | action | v7.0.1@3d3c42e5aac5ba805825da76410c181273ba90b1 | 检出代码 | MIT | 用工作流令牌读取仓库 | 2026-11-05 |
| actions/setup-python | action | v7.1.0@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 | 安装 Python | MIT | 下载 Python 构建 | 2026-11-05 |
| actions/upload-artifact | action | v7.0.2@cf430e030ddbb5b0abf93d22962f4752f3646cd9 | 上传报告、wheel、SBOM | MIT | 写入工作流制品 | 2026-11-05 |
| actions/download-artifact | action | v8.0.2@9000827ccba6bdab643e8b6fd33ac0654aef8333 | 发布作业取回构建产物，使构建与持有发布凭据的作业分开 | MIT | 读取本次运行的工作流制品 | 2026-11-05 |
| reactivecircus/android-emulator-runner | action | v2.38.0@a421e43855164a8197daf9d8d40fe71c6996bb0d | CI 的 `android` 作业：装 Android SDK 的模拟器和系统镜像，启动模拟器，跑 Android 的验收用例（M5b） | Apache-2.0（LICENSE 文件；package.json 写的是 MIT，以 LICENSE 为准，两者都在白名单内） | 在 runner 上用 sdkmanager 从 Google 的 SDK 仓库下载模拟器和系统镜像（sdkmanager 校验它们），创建并启动 AVD，运行给定脚本后关掉模拟器。不接触仓库令牌。v2.38.0 发布于 2026-07-05 | 2026-11-07 |
| pypa/gh-action-pypi-publish | action | v1.14.3@7245906fb61fa33a13554f9d5fb856fe61758086 | 发布到 PyPI（Trusted Publishing，附来源证明） | BSD-3-Clause | 使用 OIDC 令牌，仅在 `pypi` 环境中运行 | 2026-11-05 |
