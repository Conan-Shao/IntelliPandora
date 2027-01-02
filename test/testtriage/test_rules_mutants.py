# -*- coding: utf-8 -*-
"""
@File  : test_rules_mutants.py
@Time  : 2026-12-17

What mutation testing found unguarded in core/triage/rules.py
(docs/design/decisions/32 §A2): the category of most branches was tested,
and rarely the confidence or the reason -- what a person reads to decide
whether to look at the product, the environment or the test. 592 mutants of
classify() lived. Each branch here has one representative failure, and the
whole verdict is pinned: category, confidence and reason, word for word.
Reviewed when written; a change to any of them is a change to what people
are told.
"""
import pytest

from ipandora.core.triage import rules as R
from ipandora.core.triage.category import Category
from ipandora.core.triage.rules import TriageReport, classify, triage

L = R.INJECTED_MARKER
CASES = {
 'login_unreachable': dict(outcome='failed', message=R.LOGIN_MARKER + ' (HttpConnectionError: refused)'),
 'login_rejected': dict(outcome='failed', message=R.LOGIN_MARKER + ': 401 bad password'),
 'stack': dict(outcome='error', message='setup\n' + R.STACK_MARKER + ': redis is unhealthy\nmore'),
 'stack_bare': dict(outcome='error', message=R.STACK_MARKER),
 'unasserted': dict(outcome='failed', message='Failed: ' + R.UNASSERTED_MARKER + ' (1)\n  [FAIL] total == 2 (derived) | total = 1'),
 'unasserted_skipped': dict(outcome='skipped', message=R.UNASSERTED_MARKER + ' (1)'),
 'xpass': dict(outcome='failed', message='[XPASS(strict)] #12'),
 'browser': dict(outcome='error', message="playwright._impl._errors.Error: BrowserType.launch: Executable doesn't exist at /root/.cache/ms-playwright/chromium_headless_shell-1260/chrome-linux/headless_shell\n║ Please run: playwright install"),
 'browser_webkit': dict(outcome='error', message="Error: BrowserType.launch: Executable doesn't exist at /x/webkit-2388/pw_run.sh"),
 'browser_libraries': dict(outcome='error', message='Host system is missing dependencies to run browsers.\n/x/firefox-1572/'),
 'code_attribute': dict(outcome='failed', message="AttributeError: 'OrderApi' object has no attribute 'refnd'. Did you mean: 'refund'?"),
 'code_name': dict(outcome='failed', message="NameError: name 'ordr' is not defined"),
 'code_call': dict(outcome='failed', message="TypeError: OrderApi.pay() missing 1 required positional argument: 'order_id'"),
 'code_none': dict(outcome='failed', message="AttributeError: 'NoneType' object has no attribute 'id'"),
 'code_type': dict(outcome='failed', message='TypeError: unsupported operand type(s) for +: \'int\' and \'str\''),
 'field_not_there': dict(outcome='failed', message="KeyError: 'fee'\nAttributeError: response object has no field 'fee' (present: id, total)"),
 'wait_url': dict(outcome='failed', message='playwright._impl._errors.TimeoutError: Page.wait_for_url: Timeout 30000ms exceeded.'),
 'expect': dict(outcome='failed', message="AssertionError: Locator expected to have text 'Go'\nActual value: Sign In"),
 'nothing_read_code_later': dict(outcome='failed', message="Assertion failed (1/1 checks failed)\n  [FAIL] 最终成立：probe (derived) | 2 s 内读了 2 次，每次都出错，没有读到值；报的错依次是：KeyError: 'k' → NameError: name 'x' is not defined"),
 'nothing_read': dict(outcome='failed', message="Assertion failed (1/1 checks failed)\n  [FAIL] 最终成立：probe (derived) | 2 s 内读了 2 次，每次都出错，没有读到值；报的错依次是：KeyError: 'k'"),
 'nothing_read_code': dict(outcome='failed', message="Assertion failed (1/1 checks failed)\n  [FAIL] 最终成立：probe (derived) | 2 s 内读了 2 次，每次都出错，没有读到值；报的错依次是：AttributeError: 'Shop' object has no attribute 'gte'"),
 'nothing_read_locator': dict(outcome='failed', message="Assertion failed (1/1 checks failed)\n  [FAIL] 最终成立：probe (derived) | 2 s 内读了 2 次，每次都出错，没有读到值；报的错依次是：TimeoutError: Locator.inner_text: Timeout 800ms exceeded.",
                              locator_failures=[{'selector': '#nope', 'action': 'inner_text', 'verdict': 'stale_selector', 'identity': {'role': 'button', 'name': '付款'}}]),
 'nothing_read_beside_a_value': dict(outcome='failed', message="Assertion failed (2/2 checks failed)\n  [FAIL] 最终成立：probe (derived) | 2 s 内读了 2 次，每次都出错，没有读到值；报的错依次是：KeyError: 'k'\n  [FAIL] fee <= 100 (api) | fee = 120"),
 'resource_wait': dict(outcome='failed', message=R.RESOURCE_WAIT_MARKER + ' db'),
 'case_timeout_injected': dict(outcome='failed', message='Failed: Timeout (>5.0s) from pytest-timeout.',
                               faults=[{'kind': 'latency', 'description': '延迟 3 秒'}, {'kind': 'drop'}]),
 'case_timeout': dict(outcome='failed', message='Failed: Timeout (>5.0s) from pytest-timeout.'),
 'app_crash': dict(outcome='failed', message='x', app_events=[{'kind': 'crash', 'package': 'com.shop', 'detail': 'NPE at A'}]),
 'app_hang': dict(outcome='failed', message='x', app_events=[{'kind': 'hang', 'package': 'com.shop'}]),
 'app_anr': dict(outcome='failed', message='x', app_events=[{'kind': 'anr'}]),
 'perf_load_throttled': dict(outcome='failed', message=R.PERF_FAILED_MARKER + '：' + R.PERF_LOAD_MARKER + '：限速 4x CPU，30 s'),
 'perf_load': dict(outcome='failed', message=R.PERF_FAILED_MARKER + '：' + R.PERF_LOAD_MARKER + '：30 s'),
 'perf_page_500': dict(outcome='failed', message=R.PERF_FAILED_MARKER + '：' + R.PERF_ERROR_PAGE_MARKER + '：第 2 次加载返回 503'),
 'perf_page_404': dict(outcome='failed', message=R.PERF_FAILED_MARKER + '：' + R.PERF_ERROR_PAGE_MARKER + '：返回 404 ' + '5' * 300),
 'perf_browser': dict(outcome='failed', message=R.PERF_FAILED_MARKER + '：浏览器没有给出 LCP'),
 'perf_device': dict(outcome='failed', message=R.PERF_FAILED_MARKER + '：dumpsys 没有输出'),
 'a11y_include': dict(outcome='failed', message=R.A11Y_FAILED_MARKER + '：include= 的选择器 #main 什么也没找到'),
 'a11y_empty': dict(outcome='failed', message=R.A11Y_FAILED_MARKER + '：页面是空的'),
 'a11y_no_rule': dict(outcome='failed', message=R.A11Y_FAILED_MARKER + '：没有规则可跑'),
 'a11y_axe': dict(outcome='failed', message=R.A11Y_FAILED_MARKER + '：不是准入的 axe-core 4.9'),
 'a11y_page': dict(outcome='failed', message=R.A11Y_FAILED_MARKER + '：页面没有应答'),
 'injected_http': dict(outcome='failed', message='HttpTimeoutError: GET https://x ({}: 延迟 3 秒)'.format(L)),
 'injected_cli': dict(outcome='failed', message='CommandTimeoutError: deploy ({}: 断网)'.format(L)),
 'injected_mcp': dict(outcome='failed', message='McpTimeoutError: tools/call ({}: 断网)'.format(L)),
 'cli_not_started': dict(outcome='failed', message='CommandNotFoundError: no such file: kubectl'),
 'cli_timeout': dict(outcome='failed', message='CommandTimeoutError: deploy after 30 s'),
 'mcp_timeout': dict(outcome='failed', message='McpTimeoutError: tools/call after 30 s'),
 'mcp_unreachable': dict(outcome='failed', message='McpUnreachableError: http://mcp:8000'),
 'mcp_not_started': dict(outcome='failed', message='McpNotStartedError: handshake'),
 'transport': dict(outcome='failed', message='HttpConnectionError: GET https://x refused'),
 'skipped': dict(outcome='skipped', message='\n  没有测试账号\n第二行'),
 'skipped_bare': dict(outcome='skipped', message='  '),
 'error_marker': dict(outcome='error', message="fixture 'account' not found"),
 'error_bare': dict(outcome='error', message='boom'),
 'schema': dict(outcome='failed', message='[FAIL] 订单 (schema) | missing field id'),
 'a11y_rules': dict(outcome='failed', message='[FAIL] 对比度 (a11y) | color-contrast: 3 个元素'),
 'unreadable_one': dict(outcome='failed', message="[FAIL] data.total == 3 (api) | at 'data': no key 'total'"),
 'unreadable_two': dict(outcome='failed', message="[FAIL] data.total == 3 (api) | at 'data': no key 'total'\n"
                                                  "[FAIL] data.fee == 1 (api) | at 'data': no key 'fee'"),
 'defect_sources': dict(outcome='failed', message='[FAIL] fee <= 100 (api) | fee = 120\n[FAIL] ok (db) | 0 rows'),
 'mcp_gone_injected': dict(outcome='failed', message='McpServerGoneError: 连接断开 ({}: 杀掉进程)'.format(L)),
 'mcp_gone_before': dict(outcome='failed', message='McpServerGoneError: ' + R.MCP_GONE_BEFORE_MARKER + '：上一条用例里它退出了'),
 'mcp_exited': dict(outcome='failed', message='McpServerGoneError: ' + R.MCP_EXITED_MARKER + '，退出码 1'),
 'mcp_closed': dict(outcome='failed', message='McpServerGoneError: connection closed'),
 'mcp_silent': dict(outcome='failed', message="MCPError: Request 'tools/call' timed out"),
 'mcp_answer': dict(outcome='failed', message='MCPError: Unknown tool: refund'),
 'not_raised': dict(outcome='failed', message="Failed: DID NOT RAISE <class 'requests.ConnectionError'>"),
 'cli_exited': dict(outcome='failed', message='CommandFailedError: exit 2: upstream timed out'),
 'grpc_answer': dict(outcome='failed', message='status = StatusCode.NOT_FOUND\ndetails = "no order"'),
 'plain_assert': dict(outcome='failed', message='assert 2 == 3'),
 'unknown': dict(outcome='failed', message='something entirely unexpected'),
}
GRPC = ('_InactiveRpcError of RPC that terminated with:\n\tstatus = StatusCode.{}\n\tdetails = "upstream timed out"')
PERF_LINE = '[FAIL] 冷启动 (perf) | 中位数 720 ms 超过上限 704 ms'
NOISY_LINE = '[FAIL] 冷启动 (perf) | 测量不稳定：离散 40%'
REC = {'key': 'cold', 'name': '冷启动', 'unit': 'ms', 'median': 720.0, 'baseline': 612.0, 'limit': 704.0,
       'device': 'Pixel 7 / Android 14', 'regressed': True}
CASES.update({
 'grpc_answer': dict(outcome='failed', message=GRPC.format('NOT_FOUND')),
 'grpc_unavailable': dict(outcome='failed', message='E   ipandora.core.rpc.RpcUnavailableError: no answer from orders:50051'),
 'perf_noisy': dict(outcome='failed', message=NOISY_LINE),
 'perf_regressed': dict(outcome='failed', message=PERF_LINE, perf=[REC, dict(REC, key='warm', regressed=False)]),
 'perf_budget': dict(outcome='failed', message=PERF_LINE,
                     perf=[{'name': '得分', 'unit': 'score', 'median': 0.41234, 'budgets': [{'ok': False}]},
                           {'name': '占比', 'unit': 'ratio', 'median': 0.25, 'budgets': [{'ok': True}, {'gap': True}]}]),
 'perf_emulator': dict(outcome='failed', message=PERF_LINE, perf=[dict(REC, emulator=True, baseline=None, device='')]),
 'perf_emulator_quiet': dict(outcome='failed', message=PERF_LINE, perf=[dict(REC, emulator=True, regressed=False)]),
 'perf_bare': dict(outcome='failed', message=PERF_LINE, perf=[{'median': 'n/a', 'regressed': True}, 'not a record']),
 'web_stale': dict(outcome='failed', message="Timeout 5000ms waiting for '#buy'",
                   locator_failures=[{'selector': '#buy', 'verdict': 'stale_selector',
                                      'identity': {'role': 'button', 'name': '购买'}}]),
 'web_missing': dict(outcome='failed', message="waiting for '#buy'",
                     locator_failures=[{'selector': '#buy', 'verdict': 'missing', 'identity': {'role': 'button', 'name': '购买'}}]),
 'web_no_record': dict(outcome='failed', message="waiting for '#buy'", locator_failures=[{'selector': '#buy'}]),
 'web_handled_then_asserted': dict(outcome='failed', message='assert 2 == 3',
                                   locator_failures=[{'selector': '#cookie', 'verdict': 'stale_selector'}]),
 'web_latest_unnamed': dict(outcome='failed', message='Timeout',
                            locator_failures=[{'selector': '#a', 'verdict': 'missing'}, {'selector': '#b', 'verdict': 'stale_selector'}]),
 'android_stale': dict(outcome='failed', message='x', locator_failures=[{'selector': 'text=购买', 'platform': 'android', 'asserted': True,
                       'verdict': 'stale_selector', 'identity': {'role': 'Button', 'name': '购买'}}]),
 'android_gone': dict(outcome='failed', message='x', locator_failures=[{'selector': 'text=购买', 'platform': 'android', 'asserted': True}]),
 'android_unchecked': dict(outcome='failed', message='x', locator_failures=[{'selector': 'text=购买', 'platform': 'android',
                           'asserted': True, 'unchecked': True}]),
 'ios_webview_stale': dict(outcome='failed', message='x', locator_failures=[{'selector': '#buy', 'platform': 'ios', 'asserted': True,
                           'context': 'web', 'verdict': 'stale_selector', 'identity': {'role': 'button', 'name': '购买'}}]),
 'ios_safari_gone': dict(outcome='failed', message='x', locator_failures=[{'selector': '#buy', 'platform': 'ios', 'asserted': True,
                         'context': 'web', 'browser': 'safari'}]),
 'app_anr': dict(outcome='failed', message='x', app_events=[{'kind': 'anr'}]),
 'app_skipped': dict(outcome='skipped', message='没有设备', app_events=[{'kind': 'crash'}]),
})


EXPECTED = {'login_unreachable': ('environment', 'high', '登录没有完成：登录接口连不上，用例没有执行到被测系统'),
 'login_rejected': ('data', 'high', '登录没有完成：账号、口令或登录流程不对（见失败信息），不是被测系统的缺陷'),
 'stack': ('environment', 'high', '依赖环境没有起来（「redis is unhealthy」）：用例没有执行到被测系统'),
 'stack_bare': ('environment', 'high', '依赖环境没有起来（docker compose）：用例没有执行到被测系统'),
 'unasserted': ('harness', 'high', '用例写了判定却没有断言，而且判定不成立：先把它交给 assert_all()，再看被测系统对不对'),
 'unasserted_skipped': ('data', 'high', '前置条件不满足，用例没有执行：「Judgement made and never asserted (1)」'),
 'xpass': ('harness', 'medium', '标了 xfail(strict=True) 的用例通过了：它记着的缺陷可能已经修好，核对后去掉标记'),
 'browser': ('environment', 'high', '浏览器没有装好，用例没有执行。在运行用例的环境里执行 python -m playwright install chromium（浏览器的版本跟着 Playwright 走，升级以后要重新装）'),
 'browser_webkit': ('environment', 'high', '浏览器没有装好，用例没有执行。在运行用例的环境里执行 python -m playwright install webkit（浏览器的版本跟着 Playwright 走，升级以后要重新装）'),
 'browser_libraries': ('environment', 'high', '浏览器没有装好，用例没有执行。在运行用例的环境里执行 python -m playwright install --with-deps firefox（浏览器的版本跟着 Playwright 走，升级以后要重新装）'),
 'code_attribute': ('harness', 'medium', "用例自己的代码出错（「AttributeError: 'OrderApi' object has no attribute 'refnd'. Did you mean: 'refund'?」），没有走到判定"),
 'code_name': ('harness', 'medium', "用例自己的代码出错（「NameError: name 'ordr' is not defined」），没有走到判定"),
 'code_call': ('harness', 'medium', "用例自己的代码出错（「TypeError: OrderApi.pay() missing 1 required positional argument: 'order_id'」），没有走到判定"),
 'code_none': ('unknown', 'low', '失败信息里没有可识别的特征'),
 'code_type': ('unknown', 'low', '失败信息里没有可识别的特征'),
 'field_not_there': ('contract', 'medium', "用例读的字段在响应里不存在（「response object has no field 'fee' (present: id, total)」）：接口去掉、改名或改了这个字段的结构；也可能是用例写错了字段名，新写的用例先核对"),
 'wait_url': ('unknown', 'low', '待确认：Page.wait_for_url 等了 30 s 没有等到：页面没有走到用例等的那一步，也可能是用例等错了东西。看失败时的页面快照和截图'),
 'expect': ('defect', 'medium', '页面上的不是用例期望的（Playwright 的 expect 不成立）：对照失败时的页面快照和截图看实际是什么'),
 'nothing_read_code_later': ('harness', 'medium', "等待期间每次读取都因为用例自己的代码出错（「NameError: name 'x' is not defined」），没有判定到被测系统"),
 'nothing_read': ('unknown', 'low', "待确认：等待期间每次读取都出错（「KeyError: 'k'」），没有读到值，谈不上对不对。先看读取为什么出错"),
 'nothing_read_code': ('harness', 'medium', "等待期间每次读取都因为用例自己的代码出错（「AttributeError: 'Shop' object has no attribute 'gte'」），没有判定到被测系统"),
 'nothing_read_locator': ('harness', 'high', "选择器 '#nope' 失效：它什么也没找到，但页面上仍有 button 「付款」，就是它上次通过时指向的元素。改选择器即可，产品没有问题"),
 'nothing_read_beside_a_value': ('defect', 'high', 'derived/api 上的判定不成立：被测系统返回的值与判定不符'),
 'resource_wait': ('environment', 'high', '没有开始执行：它声明的共享资源在整个等待期间都被别的用例或运行占着'),
 'case_timeout_injected': ('injected', 'medium', '用例超时，而它自己注入了故障（drop、延迟 3 秒）：被测系统在这个故障下没有按时返回'),
 'case_timeout': ('environment', 'medium', '用例超过了时间上限。通常是某个依赖不再响应；如果是被测系统自己卡住，那是缺陷'),
 'app_crash': ('defect', 'high', 'App 崩溃：com.shop（「NPE at A」）。用例执行期间被测 App 自己出了问题，是产品缺陷'),
 'app_hang': ('defect', 'high', 'App 无响应，被系统看门狗终止：com.shop。用例执行期间被测 App 自己出了问题，是产品缺陷'),
 'app_anr': ('defect', 'high', 'App 无响应（ANR）。用例执行期间被测 App 自己出了问题，是产品缺陷'),
 'perf_load_throttled': ('defect', 'low', '限速下页面没有在时限内加载完（「限速 4x CPU，30 s」）：在这个 CPU 和网络下太慢。不限速也加载不完的话，是服务没有应答，那是环境问题'),
 'perf_load': ('environment', 'medium', '页面没有在时限内加载完（「30 s」）：服务没有应答，或者慢得反常'),
 'perf_page_500': ('defect', 'medium', '被测页面返回服务端错误（「第 2 次加载返回 503」）'),
 'perf_page_404': ('harness', 'low', '页面没有打开（「返回 404 55555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555555…」）：多半是用例给的地址不对，或者没有登录'),
 'perf_browser': ('environment', 'medium', '性能没有测成（「没有给出 LCP」）：浏览器没有给出性能条目。页面不应答（常见原因是对话框开着），或者动作让页面跳走了'),
 'perf_device': ('environment', 'medium', '性能没有测成（「dumpsys 没有输出」）：设备上的命令没有给出应有的输出。也可能是用例给的 Activity 或包名不对'),
 'a11y_include': ('harness', 'medium', '无障碍检查没有运行（「include= 的选择器 #main 什么也没找到」）：用例的问题。页面确实没有这一块的话，那是产品的问题'),
 'a11y_empty': ('harness', 'medium', '无障碍检查没有运行（「页面是空的」）：用例的问题。页面一直是空的话，那是产品的问题'),
 'a11y_no_rule': ('harness', 'medium', '无障碍检查没有运行（「没有规则可跑」）：用例的问题。页面一直是空的话，那是产品的问题'),
 'a11y_axe': ('environment', 'high', '无障碍检查没有运行（「不是准入的 axe-core 4.9」）：框架安装里的 axe-core 不对，重装框架'),
 'a11y_page': ('environment', 'medium', '无障碍检查没有运行（「页面没有应答」）：页面没有应答，什么都没有查到'),
 'injected_http': ('injected', 'high', '传输失败（HttpTimeoutError），发生在用例自己注入的故障（「延迟 3 秒」）期间：不是环境问题'),
 'injected_cli': ('injected', 'high', '命令没有按时结束（CommandTimeoutError），发生在用例自己注入的故障（「断网」）期间：不是环境问题'),
 'injected_mcp': ('injected', 'high', 'MCP 服务没有按时应答（McpTimeoutError），发生在用例自己注入的故障（「断网」）期间：不是环境问题'),
 'cli_not_started': ('environment', 'high', '命令没有启动（CommandNotFoundError）：可执行文件不存在或不能执行，被测的命令行工具实际上没有运行'),
 'cli_timeout': ('environment', 'medium', '命令在时限内没有结束，已被终止（CommandTimeoutError）。通常是它依赖的服务没有响应；如果是命令自己卡住，那是缺陷'),
 'mcp_timeout': ('environment', 'medium', 'MCP 服务在时限内没有应答（McpTimeoutError）。通常是它依赖的服务没有响应；如果是服务自己卡住，那是缺陷'),
 'mcp_unreachable': ('environment', 'high', '连不上 MCP 服务（McpUnreachableError）：没有收到应答，被测服务实际上什么都没测到'),
 'mcp_not_started': ('environment',
                     'medium',
                     'MCP 服务没有起来（McpNotStartedError）：握手没有完成，工具一个都没有调用到。如果是服务一启动就崩溃，那是缺陷——看它的标准错误'),
 'transport': ('environment', 'high', '传输失败（HttpConnectionError）：没有收到响应，被测系统实际上什么都没测到'),
 'skipped': ('data', 'high', '前置条件不满足，用例没有执行：「没有测试账号」'),
 'skipped_bare': ('data', 'high', '前置条件不满足，用例没有执行：skipped'),
 'error_marker': ('harness', 'high', '用例在测试体之外出错（fixture），没有调用到被测系统'),
 'error_bare': ('harness', 'high', '用例在测试体之外出错，没有调用到被测系统'),
 'schema': ('contract', 'high', '不成立的判定全是 schema 判定：响应不再符合声明的契约'),
 'a11y_rules': ('defect', 'high', '无障碍判定不成立：页面违反了 axe-core 的无障碍规则（判定里列出了规则和元素，每条规则的说明链接在产物里）'),
 'unreadable_one': ('contract', 'medium', "判定读的 data.total 在响应里读不到（「at 'data': no key 'total'」）：接口去掉、改名或改了这个字段的结构；也可能是用例的字段路径写错了，新写的用例先核对路径"),
 'unreadable_two': ('contract', 'medium', "判定读的 data.total 在响应里读不到（「at 'data': no key 'total'」）：接口去掉、改名或改了这个字段的结构；也可能是用例的字段路径写错了，新写的用例先核对路径（共 2 条判定读不到）"),
 'defect_sources': ('defect', 'high', 'api/db 上的判定不成立：被测系统返回的值与判定不符'),
 'mcp_gone_injected': ('injected', 'high', 'MCP 服务在调用期间断开，发生在用例自己注入的故障（「杀掉进程」）期间：不是环境问题'),
 'mcp_gone_before': ('environment', 'high', '这条用例没有测到：「MCP 服务已经不在了：上一条用例里它退出了」。先看那一次调用所在的用例'),
 'mcp_exited': ('defect', 'high', 'MCP 服务进程在调用期间退出：被测服务自己崩溃了，是产品缺陷（「MCP 服务进程在调用期间退出，退出码 1」）'),
 'mcp_closed': ('environment', 'medium', 'MCP 服务的连接在调用期间关闭：服务不在本次运行启动的进程里，分不清是它崩溃还是网络断开'),
 'mcp_silent': ('environment', 'medium', "MCP 服务没有应答（「Request 'tools/call' timed out」）：超时或连接关闭。如果服务是本次运行启动的而它自己退出了，那是缺陷"),
 'mcp_answer': ('defect', 'medium', 'MCP 服务返回了错误（「Unknown tool: refund」）：这是服务的应答，不是传输失败；用例没有预期这个错误'),
 'not_raised': ('defect', 'medium', '用例预期会抛出 ConnectionError，实际没有抛出：被测系统的行为和用例预期的不同'),
 'cli_exited': ('defect', 'medium', '命令以非零退出码结束（check=True）：这是被测工具自己的应答，不是环境问题；用例没有预期这个退出码'),
 'grpc_answer': ('defect', 'medium', 'gRPC 服务返回了 NOT_FOUND：这是服务的应答，不是传输失败；用例没有预期这个状态码'),
 'plain_assert': ('defect', 'medium', '一条普通 assert 不成立；改用 assert_all，失败时会带上实际值和请求证据'),
 'unknown': ('unknown', 'low', '失败信息里没有可识别的特征'),
 'grpc_unavailable': ('environment', 'high', '传输失败（RpcUnavailableError）：没有收到响应，被测系统实际上什么都没测到'),
 'perf_noisy': ('environment', 'high', '测量不稳定：冷启动 的样本离散太大，判不了快慢。换一台空闲的设备、关掉后台任务，或多测几次'),
 'perf_regressed': ('defect',
                    'medium',
                    '性能退化：测量稳定，中位数超出了预算或基准（冷启动 中位数 720 ms，基准 612 ms，上限 704 ms，Pixel 7 / Android 14）'),
 'perf_budget': ('defect', 'medium', '性能退化：测量稳定，中位数超出了预算或基准（得分 中位数 0.412）'),
 'perf_emulator': ('unknown', 'low', '待确认：模拟器上的性能判定不成立（冷启动 中位数 720 ms）。模拟器的快慢受宿主机影响，请在真机上复测'),
 'perf_emulator_quiet': ('unknown', 'low', '待确认：模拟器上的性能判定不成立。模拟器的快慢受宿主机影响，请在真机上复测'),
 'perf_bare': ('defect', 'medium', '性能退化：测量稳定，中位数超出了预算或基准（? 中位数 —）'),
 'web_stale': ('harness', 'high', "选择器 '#buy' 失效：它什么也没找到，但页面上仍有 button 「购买」，就是它上次通过时指向的元素。改选择器即可，产品没有问题"),
 'web_missing': ('defect', 'low', "待确认：'#buy' 什么也没找到，页面上也没有 button 「购买」，而这条用例上次通过时它还在。可能被删掉或改了名：除非是有意的改动，否则是产品缺陷。请看截图"),
 'web_no_record': ('unknown', 'low', "待确认：'#buy' 什么也没找到，而且没有它在通过的运行里指向什么的记录，分不清是选择器失效还是元素真的没了。请看截图"),
 'web_handled_then_asserted': ('defect', 'medium', '一条普通 assert 不成立；改用 assert_all，失败时会带上实际值和请求证据'),
 'web_latest_unnamed': ('harness', 'high', "选择器 '#b' 失效：它什么也没找到，但页面上仍有 ? 「?」，就是它上次通过时指向的元素。改选择器即可，产品没有问题"),
 'android_stale': ('harness', 'medium', '选择器 text=购买 什么也没找到，但当时界面的控件树里有同名控件 Button 「购买」：多半是选择器写错或过时（属性、层级或序号不对），App 没有问题。请看控件树'),
 'android_gone': ('unknown', 'low', '待确认：选择器 text=购买 什么也没找到，当时界面的控件树里也没有同名控件。可能控件被删掉或改了名，也可能界面还没走到这一步。请看截图和控件树'),
 'android_unchecked': ('unknown', 'low', '待确认：选择器 text=购买 什么也没找到，而失败时没能取到控件树（页面已经不在，或服务没有返回），分不清是选择器写错还是控件真的没了。请看截图'),
 'ios_webview_stale': ('harness', 'medium', '选择器 #buy 什么也没找到，但当时 App 内网页的 HTML 里有同名元素 button 「购买」：多半是选择器写错或过时（属性、层级或序号不对），App 没有问题。请看网页的 HTML'),
 'ios_safari_gone': ('unknown',
                     'low',
                     '待确认：选择器 #buy 什么也没找到，当时网页的 HTML 里也没有同名元素。可能元素被删掉或改了名，也可能界面还没走到这一步。请看截图和网页的 HTML'),
 'app_skipped': ('data', 'high', '前置条件不满足，用例没有执行：「没有设备」')}


@pytest.mark.parametrize('name', sorted(CASES))
def test_each_branch_says_what_it_says(name):
    _f = classify('t.py::c', **CASES[name])
    assert (_f.category, _f.confidence, _f.reason) == EXPECTED[name]


def test_every_branch_has_its_verdict():
    assert sorted(CASES) == sorted(EXPECTED)


def test_the_next_step_follows_the_category():
    for _name, _kw in CASES.items():
        _f = classify('t.py::c', **_kw)
        assert _f.next_step == R.NEXT_STEP[_f.category], _name


class _Case:
    def __init__(self, nodeid, outcome, message, **kw):
        self.nodeid, self.outcome, self.message = nodeid, outcome, message
        for _k, _v in kw.items():
            setattr(self, _k, _v)


class _Run:
    def __init__(self, cases):
        self.cases = cases
        self.failures = [_c for _c in cases if _c.outcome in ('failed', 'error')]


class TestTheRunLevelReport:

    def test_what_it_says(self):
        _run = _Run([_Case('t.py::a', 'failed', 'assert 1 == 2'),
                     _Case('t.py::b', 'failed', 'HttpConnectionError: refused'),
                     _Case('t.py::c', 'failed', 'assert 0'),
                     _Case('t.py::s', 'skipped', 'no data')])
        _out = triage(_run).to_dict()
        assert (_out['headline'], _out['by_category'], _out['blames_system_under_test']) == (
            '2 defect, 1 environment', {'defect': 2, 'environment': 1}, 2)
        assert [_f['nodeid'] for _f in _out['findings']] == ['t.py::a', 't.py::b', 't.py::c']
        assert 'analysis' not in _out

    def test_skipped_cases_on_request(self):
        _run = _Run([_Case('t.py::s', 'skipped', 'no data')])
        assert triage(_run).findings == []
        assert [_f.category for _f in triage(_run, include_skipped=True).findings] == [Category.DATA]

    def test_an_analysis_when_there_is_one(self):
        _report = TriageReport(findings=[], analysis='根因：数据库连接池耗尽')
        assert _report.to_dict() == {'headline': 'nothing to triage', 'by_category': {},
                                     'blames_system_under_test': 0, 'findings': [],
                                     'analysis': '根因：数据库连接池耗尽'}

    def test_what_a_case_carries_reaches_the_rules(self):
        _run = _Run([_Case('t.py::a', 'failed', 'x', app_events=[{'kind': 'crash', 'package': 'com.shop'}],
                           locator_failures=None, faults=None, perf=None)])
        assert triage(_run).findings[0].category == Category.DEFECT


class TestHowAMeasurementIsQuoted:

    def test_each_unit(self):
        assert R._perf_line({'name': '冷启动', 'unit': 'ms', 'median': 612.345, 'baseline': 600, 'limit': 660.04,
                             'device': 'Pixel 7'}) == '冷启动 中位数 612.3 ms，基准 600 ms，上限 660 ms，Pixel 7'
        assert R._perf_line({'name': '卡顿', 'unit': 'ratio', 'median': 0.1234}) == '卡顿 中位数 12.3%'
        assert R._perf_line({'name': '得分', 'unit': 'score', 'median': 0.5}) == '得分 中位数 0.500'
        assert R._perf_line({'key': 'fps', 'median': 1.5e20}) == 'fps 中位数 1.5e+20 '

    def test_several_regressions_and_noisy_series(self):
        _two = [{'name': 'a', 'unit': 'ms', 'median': 1, 'regressed': True},
                {'name': 'b', 'unit': 'ms', 'median': 2, 'regressed': True}]
        _f = classify('t.py::c', 'failed', '[FAIL] a (perf) | x', perf=_two)
        assert _f.reason == '性能退化：测量稳定，中位数超出了预算或基准（a 中位数 1 ms；b 中位数 2 ms）'
        _f = classify('t.py::c', 'failed', '[FAIL] b (perf) | 测量不稳定\n[FAIL] a (perf) | 测量不稳定：x')
        assert _f.reason.startswith('测量不稳定：a、b 的样本离散太大')
        _f = classify('t.py::c', 'failed', '[FAIL] a (perf) | x', perf=[])
        assert _f.reason == '性能退化：测量稳定，中位数超出了预算或基准'


class TestTriageReadsEveryCase:

    def test_every_field_reaches_the_rules(self):
        _run = _Run([
            _Case('t.py::l', 'failed', "waiting for '#buy'",
                  locator_failures=[{'selector': '#buy', 'verdict': 'stale_selector'}]),
            _Case('t.py::f', 'failed', 'Failed: Timeout (>5.0s) from pytest-timeout.', faults=[{'kind': 'drop'}]),
            _Case('t.py::p', 'failed', '[FAIL] a (perf) | x', perf=[{'name': 'a', 'unit': 'ms', 'median': 1,
                                                                    'emulator': True}]),
            _Case('t.py::s', 'skipped', 'no data')])
        assert [(_f.nodeid, _f.category) for _f in triage(_run, include_skipped=True).findings] == [
            ('t.py::l', Category.HARNESS), ('t.py::f', Category.INJECTED), ('t.py::p', Category.UNKNOWN),
            ('t.py::s', Category.DATA)]

    def test_something_that_is_not_a_run(self):
        assert triage(object()).findings == [] and triage(object(), include_skipped=True).findings == []


class TestWhereABranchStarts:

    def test_a_login_that_timed_out_is_the_environment(self):
        assert classify('t.py::c', 'failed', R.LOGIN_MARKER + ': read timed out').category == Category.ENVIRONMENT

    def test_a_timeout_that_is_not_the_case_limit(self):
        # a client's own "Timeout (>5s)" is not pytest-timeout ending the case
        _f = classify('t.py::c', 'failed', 'ReadTimeout: Timeout (>5s) reading https://x')
        assert (_f.category, _f.reason) == (Category.ENVIRONMENT, '传输失败（ReadTimeout）：没有收到响应，被测系统实际上什么都没测到')
        assert classify('t.py::c', 'failed', 'pytest-timeout is installed\nassert 1 == 2').category == Category.DEFECT

    @pytest.mark.parametrize('marker', [R.PERF_FAILED_MARKER, R.A11Y_FAILED_MARKER])
    def test_a_skipped_case_is_a_precondition(self, marker):
        _f = classify('t.py::c', 'skipped', marker + '：没有设备')
        assert (_f.category, _f.reason) == (Category.DATA, '前置条件不满足，用例没有执行：「{}：没有设备」'.format(marker))

    def test_what_a_verdict_was_read_from(self):
        assert classify('t.py::c', 'failed', '[FAIL] 订单 (schema) | x').check_sources == ['schema']
        assert classify('t.py::c', 'failed', '[FAIL] a (api) | 1\n[FAIL] b (db) | 2').check_sources == ['api', 'db']
        assert classify('t.py::c', 'failed', 'assert 1 == 2').check_sources == []


class TestWhichLocatorFailure:
    """
    Of the selectors that found nothing, the one the failure names decides; failing that, the latest,
    but only when no judgement failed for some other reason. Every case before had the named one last.
    """
    A = {'selector': '#cookie', 'verdict': 'stale_selector', 'identity': {'role': 'button', 'name': '同意'}}
    B = {'selector': '#buy', 'verdict': 'missing', 'identity': {'role': 'button', 'name': '购买'}}

    def test_the_one_named_even_when_another_came_later(self):
        _f = classify('t.py::c', 'failed', "Timeout waiting for locator('#cookie')", locator_failures=[self.A, self.B])
        assert (_f.category, _f.confidence) == (Category.HARNESS, 'high') and "'#cookie'" in _f.reason

    def test_the_latest_when_none_is_named(self):
        _f = classify('t.py::c', 'failed', 'Timeout', locator_failures=[self.A, self.B])
        assert (_f.category, _f.confidence) == (Category.DEFECT, 'low') and "'#buy'" in _f.reason

    def test_none_when_a_judgement_failed_and_none_is_named(self):
        _f = classify('t.py::c', 'failed', 'assert total == 3', locator_failures=[self.A, self.B])
        assert _f.reason == '一条普通 assert 不成立；改用 assert_all，失败时会带上实际值和请求证据'

    def test_named_and_asserted(self):
        _f = classify('t.py::c', 'failed', "assert '#cookie' is visible", locator_failures=[self.A, self.B])
        assert _f.category == Category.HARNESS and "'#cookie'" in _f.reason

    def test_a_record_without_a_selector(self):
        _f = classify('t.py::c', 'failed', 'Timeout', locator_failures=[{'verdict': 'missing'}])
        assert _f.reason.startswith("待确认：'?' 什么也没找到")


class TestTheProcessThatRanIt:
    HARNESS, ENVIRONMENT, UNKNOWN = Category.HARNESS, Category.ENVIRONMENT, Category.UNKNOWN

    @pytest.mark.parametrize('message, expected', [
        ('Failed: os._exit(0) ' + R.EXIT_CALLED_MARKER, (HARNESS, 'medium', '用例或它调用的代码要结束运行用例的进程（os._exit）：放到子进程里测')),
        ('x\nE   os._exit(3)：' + R.EXIT_CALLED_MARKER, (HARNESS, 'medium', '用例或它调用的代码要结束运行用例的进程（os._exit）：放到子进程里测')),
        ("worker 'gw0' crashed while running 't.py::c'",
         (UNKNOWN, 'low', '运行它的 worker 进程没了：段错误、内存不足，或者有代码直接结束了进程')),
        ('这条用例运行的时候，进程以退出码 7 结束', (HARNESS, 'medium', '有代码直接结束了运行用例的进程（退出码 7）：放到子进程里测')),
        ('这条用例运行的时候，进程被 SIGKILL 结束', (ENVIRONMENT, 'medium', '运行用例的进程被外面结束了（SIGKILL），常见的原因是内存不足')),
        ('这条用例运行的时候，进程被 SIGTERM 结束', (ENVIRONMENT, 'medium', '运行用例的进程被外面结束了（SIGTERM）')),
        ('这条用例运行的时候，进程被 SIGHUP 结束', (ENVIRONMENT, 'medium', '运行用例的进程被外面结束了（SIGHUP）')),
        ('这条用例运行的时候，进程被 SIGINT 结束', (ENVIRONMENT, 'medium', '运行用例的进程被外面结束了（SIGINT）')),
        ('这条用例运行的时候，进程被 SIGSEGV 结束',
         (UNKNOWN, 'low', '运行用例的进程崩溃了（SIGSEGV），出在 C 代码里：是被测的库，就是它的缺陷；是驱动或别的依赖，就不是'))])
    def test_it_ended(self, message, expected):
        _f = classify('t.py::c', 'failed', message)
        assert (_f.category, _f.confidence, _f.reason) == expected
        assert classify('t.py::c', 'skipped', message).category == Category.DATA


class TestWhatPythonNames:
    """`raised` is the exception by its type, first; only its first line is asked what it is."""

    def test_the_first_line_alone(self):
        for _raised in ('ValueError: the answer was\n[XPASS(strict)]\nx', 'ValueError: x\nTimeout (>5.0s) from pytest-timeout',
                        'ValueError: x\n' + R.STACK_MARKER + ': db'):
            _f = classify('t.py::c', 'failed', _raised, raised=_raised)
            assert (_f.category, _f.reason) == (Category.UNKNOWN, '失败信息里没有可识别的特征')
        _f = classify('t.py::c', 'failed', 'ConnectionError: refused\nby x', raised='ConnectionError: refused\nby x')
        assert (_f.category, _f.confidence) == (Category.ENVIRONMENT, 'high')

    def test_raised_while_a_judgement_had_failed(self):
        _message = 'AssertionError: Assertion failed (1/1 checks failed)\n\n  [FAIL] a (api) | 1\nConnectionError: refused'
        assert classify('t.py::c', 'failed', _message, raised='ConnectionError: refused').category == Category.ENVIRONMENT
        assert classify('t.py::c', 'failed', _message, raised='AssertionError: Assertion failed (1/1 checks failed)').category == Category.DEFECT

    def test_nothing_at_all(self):
        assert classify('t.py::c', 'failed', '').reason == classify('t.py::c', 'failed', None).reason == '失败信息里没有可识别的特征'


class TestAFaultThatMissed:
    MISSED = {'kind': 'latency', 'description': '延迟 3 s', 'hit': False}
    SAID = '。用例注入的故障没有打中（{}），失败不是它引起的：先确认被测系统走它'

    def test_it_is_said(self):
        _f = classify('t.py::c', 'failed', 'assert 1 == 2', faults=[self.MISSED, {'kind': 'down', 'hit': False}, {'kind': 'x', 'hit': True}])
        assert _f.category == Category.DEFECT
        assert _f.reason == classify('t.py::c', 'failed', 'assert 1 == 2').reason + self.SAID.format('down、延迟 3 s')

    def test_nothing_is_said_of_one_that_hit_or_of_a_skip(self):
        _plain = classify('t.py::c', 'failed', 'assert 1 == 2').reason
        assert classify('t.py::c', 'failed', 'assert 1 == 2', faults=[dict(self.MISSED, hit=True)]).reason == _plain
        assert classify('t.py::c', 'failed', 'assert 1 == 2', faults=[dict(self.MISSED, hit=None)]).reason == _plain
        assert '没有打中' not in classify('t.py::c', 'skipped', 'x', faults=[self.MISSED]).reason

    def test_an_error_meanwhile_is_not_its_doing(self):
        _message = 'HttpConnectionError: refused ({}: 延迟 3 s)'.format(R.INJECTED_MARKER)
        for _faults, _category in (([self.MISSED], Category.ENVIRONMENT), ([dict(self.MISSED, hit=True)], Category.INJECTED),
                                   ([self.MISSED, dict(self.MISSED, hit=True)], Category.INJECTED), ([], Category.INJECTED)):
            _f = classify('t.py::c', 'failed', _message, faults=_faults, raised=_message)
            assert _f.category == _category, _f.reason
            assert ('没有打中' in _f.reason) == (_category == Category.ENVIRONMENT)
