# Security Policy / 安全问题上报

## Reporting a vulnerability

Please do **not** open a public issue for a security problem.

Report it privately through GitHub: on this repository, open the **Security** tab and choose **Report a vulnerability**. Include the version, what an attacker could do, and steps to reproduce. Remove real credentials and internal addresses from anything you attach.

We aim to acknowledge a report within 5 working days, and will tell you whether it is accepted, what the fix plan is, and when a fixed release is out.

## 上报方式

安全问题请**不要**提公开的 Issue。

在本仓库的 **Security** 页面点 **Report a vulnerability**，私下上报。写明版本、攻击者能做到什么、复现步骤。附带的日志和报告先去掉真实的凭据和内网地址。

我们争取在 5 个工作日内回复，告知是否确认、修复计划和修复版本的发布时间。

## 支持的版本

只对最新发布的版本做安全修复。

## 这个项目自己怎么做

框架运行在 CI 里，持有测试账号和密钥，并在被测环境中执行代码。对第三方组件的准入、锁定、扫描和发布，规则见 [第三方组件安全准入与漏洞扫描](docs/design/decisions/15-第三方组件安全准入与漏洞扫描.md)，每天的扫描结果公开在 [安全报告](docs/security/report.md)，暂时无法修复的漏洞及理由列在 [漏洞例外](docs/security/exceptions.md)。
