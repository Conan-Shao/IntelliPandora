# IntelliPandora

A test framework built on pytest. pytest tells you whether anything failed; IntelliPandora also answers **whether a pass can be trusted**: what each test verified, what it did not, what is verified less than last time, and who should fix each failure.

Tests stay ordinary pytest tests, and an existing suite runs unchanged. The framework carries no business logic: tests, flows and environment configuration live in your own repository.

The full documentation is in Chinese ([README.md](README.md), [docs/guide](docs/guide/README.md)). This page is an overview.

## Why not plain pytest

A pytest assertion is an exception: one that holds leaves no record. So pytest cannot say what a passing test verified, why a test with no assertion also passes, or what is verified less than last time.

That last question matters most when an AI agent writes or edits the tests. An agent can make a suite pass by deleting the test that exposed the defect, or by loosening an assertion, instead of fixing the code.

IntelliPandora records every judgement and compares it with a baseline committed to the repository. A judgement removed, a bound loosened, an expected value changed, a test newly skipped: each is listed in the report and can fail CI (`--fail-on-weakened`). A reviewer reads only what is listed.

## What it tests

Every outward entry of a product, with the same judgements, evidence and gates:

- **Interfaces**: HTTP, gRPC, Kafka, and the layer scripts and agents call -- command-line tools and MCP servers. An MCP server's whole surface, or a command-line tool's options and subcommands, can be kept as a contract baseline: a change that breaks callers fails the judgement.
- **User interfaces**: Web (Playwright), Android (uiautomator2), iOS (Appium XCUITest), including H5 inside an app and websites in the phone's browser; screenshot comparison; app performance (launch, frames, CPU, memory); web performance (Core Web Vitals, optionally on a throttled CPU and network); accessibility checks (WCAG rules, with axe-core).
- **AI agents themselves**: success rate over repeated trials, tool calls, safety probes, regression gates.

For distributed systems there are consistency checks, fault injection, service orchestration with docker compose, and cross-service traces.

How far each item is verified is in the [support matrix](docs/guide/support.md) (Chinese). Only what CI runs against the real thing is called verified.

## What you get on top of pytest

- **Checks as values.** `assert_all` reports every failed judgement at once, each with the actual value, the expected value and its source. Plain `assert` and Playwright's `expect` are recorded too.
- **Zero-judgement detection.** A test that passed without judging anything is `UNVERIFIED`, not a pass.
- **A judgement baseline.** Weakened tests are listed and can be gated, as above.
- **Failure triage.** Each failure is classified by rule as a product defect, a contract change, an environment problem, an injected fault, missing data, or a broken test. A broken environment does not read as a broken product.
- **Evidence.** Requests and responses, commands and their output, screenshots, a failing page as text (its accessibility snapshot), element trees, device logs, crash reports and traces are kept with the test that produced them, with credentials redacted.
- **One run, three readers.** `ipandora run` writes HTML, JSON and JUnit XML from the same data. `core.runner.run()` returns a structured result. An optional MCP server (`ipandora mcp`) gives agents the same run.
- **Drivers used as they are.** Playwright, uiautomator2, Appium and grpcio are handed to the test unwrapped; the framework adds judgement, evidence and triage around them.
- **No LLM at test time.** LLM support is optional, off by default, and structurally kept out of the judgement path: `core/` cannot import `ai/`, and CI runs once with `ai/` deleted.

## Install and run

Python 3.11 or later (3.10 is no longer supported since 2026-12: it reached end of life, and fixes in its dependencies no longer run on it).

```shell
pip install intellipandora                 # core
pip install "intellipandora[web]"          # optional groups: parallel, web, visual, android, ios, grpc, kafka, mcp, inspect, stats, ai
ipandora init my-tests && cd my-tests && ipandora run tests
```

```python
from ipandora.core import api
from ipandora.core.assertion import assert_all, field, status_ok


class OrderService:
    @api.http.post(path="api/order/create")
    def create(self, amount):
        return dict(json={"amount": amount})


def test_create_order():
    r = OrderService().create(100)
    assert_all(                                   # every failure reported at once
        status_ok(r),
        field(r, 'data.amount') == 100,
        field(r, 'data.items').each('price').decimal() > 0,
    )
```

```shell
ipandora run tests --update-baseline      # accept this run's judgements as the baseline (commit conf/judgements.json)
ipandora run tests --fail-on-weakened     # fail when the tests judge less than the baseline
ipandora mcp                              # serve the same run to an agent over MCP
```

## Relation to other tools

| Tool | Its job | Ours |
|---|---|---|
| pytest | discover and run tests, fixtures, plugins | built on it; adds recorded judgements, triage, reports, a programmable runner and MCP |
| Playwright, uiautomator2, Appium, requests | drive the system under test | used as they are; we judge the result and keep the evidence |
| Natural-language device and browser agents | explore, smoke-test and reproduce bugs | deterministic verdicts for regression; such agents can help write tests, they do not judge |

## Contributing and security

- [CONTRIBUTING.md](CONTRIBUTING.md): the rules, the gates, and where business-specific code belongs (your repository, through extension points).
- [SECURITY.md](SECURITY.md): report vulnerabilities privately. Third-party components are vetted, locked with hashes and scanned daily; the results are public in the [security report](docs/security/report.md).

## License

Apache License 2.0
