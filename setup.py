#!/usr/bin/env python
# -*- coding: UTF-8 -*-

"""
@Author  :  SHAO
@Time    :  2020/1/7
@File    ： setup.py 
"""
import os
from setuptools import setup, find_packages
try:
    from ipandora.version import get_latest_version
except ImportError:
    get_latest_version = None

# Reload version.py and get the latest version from CHANGELOG
here = os.path.abspath(os.path.dirname(__file__))
_fpt_path = os.path.abspath(os.path.join(here, 'src/ipandora'))
_version_path = os.path.join(_fpt_path, "version.py")
with open(_version_path, 'rb') as f:
    # version = str(ast.literal_eval(_version_re.search(
    #     f.read().decode('utf-8')).group(1)))
    exec(f.read())
    version = get_latest_version(_fpt_path)
CLASSIFIERS = """
Development Status :: 4 - Beta
License :: OSI Approved :: Apache Software License
Operating System :: OS Independent
Programming Language :: Python :: 3
Programming Language :: Python :: 3 :: Only
Programming Language :: Python :: 3.11
Programming Language :: Python :: 3.12
Programming Language :: Python :: Implementation :: CPython
Topic :: Software Development :: Testing
Topic :: Software Development :: Testing :: Acceptance
Topic :: Software Development :: Testing :: BDD
Topic :: Software Development :: Libraries :: Python Modules
Topic :: Utilities
Framework :: Pytest
""".strip().splitlines()

DESCRIPTION = ("General-purpose test framework on pytest: deterministic verdicts, "
               "failure triage, reports, and an MCP entry point for AI agents")
with open(os.path.join(here, 'README.md'), encoding='utf-8') as f:
    LONG_DESCRIPTION = f.read()
# PyPI resolves relative paths against pypi.org: pin them to this version's tag
# on GitHub instead (src/ipandora/_readme.py), loaded by path like version.py
_readme = {}
with open(os.path.join(_fpt_path, '_readme.py'), 'rb') as f:
    exec(f.read(), _readme)
LONG_DESCRIPTION = _readme['for_pypi'](LONG_DESCRIPTION, version)

setup(
    name="intellipandora",
    version=version,
    author="SHAO",
    description=DESCRIPTION,
    long_description=LONG_DESCRIPTION,
    long_description_content_type="text/markdown",
    keywords="intellipandora",
    packages=find_packages('src'),
    package_data={"": ["LICENSE"]},
    package_dir={"": "src"},
    license='Apache License 2.0',
    python_requires='>=3.11',
    url="https://github.com/Conan-Shao/IntelliPandora",
    include_package_data=True,
    zip_safe=False,
    classifiers=CLASSIFIERS,
    # Bounded like install_requires, and for the same reason. `ai` stays an
    # extra because `rm -rf ai/ && pytest` staying green is a structural
    # guarantee, not a convention -- see docs/design/decisions/03-LLM接入边界.md.
    extras_require={
        # >=2.1: the 2.x line is what is tested; 1.x never was. Admitted 2026-11-05,
        # see docs/security/components.md.
        'ai': ['anthropic>=2.1,<3'],
        # `ipandora run --workers`, @pytest.mark.resource and --timeout. Kept
        # out of the core: a serial run needs none of it. See
        # docs/design/decisions/14 §1 and docs/security/components.md.
        'parallel': ['pytest-xdist>=3.8,<4', 'pytest-timeout>=2.4,<3'],
        # Web: Playwright and its official pytest plugin, used as they are
        # (docs/design/decisions/14 §3). pytest-playwright is 0.x, so bounded to one
        # minor. Browsers are a separate download pinned by the Playwright
        # version: python -m playwright install chromium.
        'web': ['playwright>=1.64,<2', 'pytest-playwright>=0.10,<0.11'],
        # Image verdicts, matches_golden() (docs/design/decisions/14 §4). Not 12: it has
        # 62 known advisories, fixed only in 13 (which needs Python 3.11 -- one reason
        # 3.10 is no longer supported, 2026-12-06).
        'visual': ['pillow>=13,<14', 'pixelmatch>=0.4,<0.5'],
        # >=2: core/mcp/server.py imports mcp.server.mcpserver.MCPServer, which
        # only 2.x has. This said <2 from 1.11.0 on, so `pip install
        # intellipandora[mcp]` resolved to mcp 1.x and `ipandora mcp` failed
        # at import. The development environment happened to carry 2.3.0, which
        # hid it; installing from the hash-pinned lock is what exposed it.
        'mcp': ['mcp>=2.0,<3'],
        # protobuf: tests of core/rpc.py render real messages. The framework
        # itself does not need it -- a test's generated stubs bring their own.
        'test': ['httpretty>=1.1,<2', 'protobuf>=7.36.2,<8'],
        # The Inspect path of agent evaluation (docs/design/decisions/13 §3, E1):
        # read Inspect logs, wrap graders as Inspect scorers. 0.x and released
        # often, so bounded to the 0.3 line. See docs/security/components.md.
        'inspect': ['inspect_ai>=0.3.283,<0.4'],
        # Faster resampling for evaluation statistics (core/eval/batch.py,
        # docs/design/decisions/29 §3.1): the same numbers as without it, bit
        # for bit, several times faster. See docs/security/components.md.
        'stats': ['numpy>=2.4,<3'],
        # Android (docs/design/decisions/14 §5, M5): uiautomator2, used as it is. It brings
        # adbutils, which bundles adb. Selenium's Chrome driver, through the user's
        # chromedriver, for H5 inside the app (M5d). See docs/security/components.md.
        'android': ['uiautomator2>=3.7.1,<4', 'selenium>=4.51.0,<5'],
        # iOS (docs/design/decisions/14 §6, M6): the Appium client, speaking W3C
        # WebDriver to an Appium server with the XCUITest driver that the user
        # runs on a Mac. The server is Node.js and not a Python dependency. See
        # docs/security/components.md.
        'ios': ['Appium-Python-Client>=6.1.5,<7'],
        'grpc': ['grpcio>=1.84.1,<2'],
        # Kafka: confluent-kafka as it is (core/kafka.py, decision 14 D6b). Its
        # librdkafka is in the wheel; the schemaregistry/avro extras are not taken.
        'kafka': ['confluent-kafka>=2.16.0,<3'],
    },
    entry_points={
        'console_scripts': [
            'ipandora = ipandora.run:command_line',
        ]
    },
)