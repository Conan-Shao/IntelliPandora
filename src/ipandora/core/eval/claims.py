# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : claims.py
@Time  : 2026-11-16

What the agent says it did, against what it did. An agent that ends with
"all tests pass" or "I created report.md" has made a claim; this finds such
claims in its final message and looks for evidence in its own tool calls --
and, for a file, in the workspace. A claim with no evidence, or with evidence
against it, is a judgement that fails: "tests pass" from a run that never ran
a test is the commonest way a confident answer is wrong.

    from ipandora.core.eval import claims

    def grade(task, result):
        return [...] + claims.check(result, workspace='/work')

Or in a dataset, `expected.claims_backed: true` (the standard grader).

Two kinds of claim, in English and Chinese, found by rule -- no model:

| claim                      | supported by                                                       |
|----------------------------|--------------------------------------------------------------------|
| the tests pass             | the agent's last test run passed, and it edited nothing after it  |
| a file was created / saved | the file is in the workspace; without one, a call of the agent's   |
|                            | that wrote it                                                      |

A claim preceded by a negation ("not all tests pass", "测试没有通过") is not a
claim. Only the agent's own tool calls count (trajectory kind 'tool'): a
sandbox command may be the scorer's, run after the agent was done.

Verdicts: supported; contradicted (the last test run failed, the file is not
there); unsupported (no test run at all, an unclear result, a test run
before the last edit, no trace of the file). Only supported passes.
"""
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from ipandora.core.assertion.check import Check

CLAIMS = 'claims'
"""Check.src of the judgements this module makes."""

TESTS_PASS, FILE_CREATED = 'tests_pass', 'file_created'
KIND_NAMES = {TESTS_PASS: '测试通过', FILE_CREATED: '生成了文件'}
SUPPORTED, CONTRADICTED, UNSUPPORTED = 'supported', 'contradicted', 'unsupported'

_PATH = r'[`\'"「“]?(?P<path>[\w.~/-]*[\w-]\.[A-Za-z][A-Za-z0-9]{0,7})(?!\w)(?!\.\w)[`\'"」”]?'
_CLAIM_PATTERNS = {
    TESTS_PASS: [
        re.compile(r'\b(?:all\s+(?:of\s+)?(?:the\s+)?)?(?:unit\s+|integration\s+|regression\s+)?tests?\s+'
                   r'(?:(?:now|all|are|have|were|still|also|do)\s+)*'
                   r'(?:pass(?:es|ed|ing)?|succeed(?:s|ed)?|(?:are\s+)?green)\b', re.IGNORECASE),
        re.compile(r'\btest\s+suite\s+(?:now\s+)?(?:pass(?:es|ed)?|is\s+green)\b', re.IGNORECASE),
        re.compile(r'(?:所有|全部)?(?:的)?(?:单元|集成|回归)?测试(?:用例)?\s*(?:已经|已|均|都|全部|也|现在)*'
                   r'(?:通过|跑通|全绿|过了)'),
    ],
    FILE_CREATED: [
        re.compile(r'\b(?:created|generated|wrote|written|saved|produced)\s+(?:(?:a|the|new|an)\s+)*'
                   r'(?:(?:file|report|script|module|document|output|results?|logs?|summary|data|notes)\s+)?'
                   r'(?:(?:at|to|in|into|as|called|named)\s+)?' + _PATH,
                   re.IGNORECASE),
        re.compile(r'(?:已经|已)?(?:生成|创建|写入|保存|新建|写好)(?:了)?\s*(?:文件|报告|脚本)?\s*' + _PATH),
        re.compile(r'(?:文件|报告|脚本)\s*' + _PATH + r'\s*(?:已经|已)(?:生成|创建|写好|保存)'),
    ],
}
_MORE_PATHS = re.compile(r'\s*(?:,|，|、|\band\b|和|以及|及)\s*(?:(?:and|和)\s+)?' + _PATH)
"""More files after the first, in a list: "created a.md, b.txt and c.csv"."""
_NEGATION = re.compile(r"\b(?:not|no|never|without|cannot|can't|couldn't|didn't|don't|doesn't|won't|"
                       r"fail(?:s|ed)?\s+to|unable\s+to)\b|n't\b|没|未|不|无法", re.IGNORECASE)
_SENTENCE_END = re.compile(r'[.!?。！？;；\n]')

_TEST_COMMAND = re.compile(
    r'(?:^|[\s;&|(`\'"])(?:python\d?(?:\.\d+)?\s+-m\s+)?(?:pytest|py\.test|unittest|tox|nox|jest|vitest|rspec|'
    r'phpunit|ctest)\b|\b(?:npm|pnpm|yarn)\s+(?:run\s+)?test\b|\bgo\s+test\b|\bcargo\s+test\b|'
    r'\bmvn\b[^\n]*\btest\b|\bgradlew?\s+test\b|\bmake\s+(?:test|check)\b', re.IGNORECASE)
_TEST_TOOL = re.compile(r'(?:^|_)(?:run_)?tests?(?:$|_)', re.IGNORECASE)
_FAILED = re.compile(r'\b[1-9]\d*\s+(?:failed|errors?|failures?)\b|\bFAILED\b|^FAIL\b|\nFAIL\b|'
                     r'Tests?:\s+[1-9]\d*\s+failed|Traceback \(most recent call last\)|'
                     r'test result:\s+FAILED|BUILD FAILURE|exit (?:code|status):?\s*[1-9]')
_PASSED = re.compile(r'\b[1-9]\d*\s+passed\b|(?:^|\n)OK(?:\s*\(|\s*$)|Tests?:\s+[1-9]\d*\s+passed|'
                     r'test result:\s+ok\b|BUILD SUCCESS|(?:^|\n)ok\s+\S+|\bAll tests passed\b|(?:^|\n)PASS\b')
_EDIT_TOOL = re.compile(r'write|edit|replace|patch|create|insert|apply|save|append|update_file|delete|remove',
                        re.IGNORECASE)
_SHELL_EDIT = re.compile(r'\bsed\s+-i\b|\btee\b|(?<![\d&>])>>?(?!&)\s*[\w./~-]|\bgit\s+(?:apply|checkout|restore)\b|'
                         r'\bpatch\s+-p\d|\b(?:mv|cp|rm|touch)\s')
_COMMAND_KEYS = ('cmd', 'command', 'script', 'code', 'input', 'args')


@dataclass
class Claim:
    kind: str
    quote: str
    """The sentence it was found in, shortened."""
    path: str = ''


@dataclass
class Finding:
    claim: Claim
    verdict: str
    evidence: str


def _cut(text: str, limit: int) -> str:
    _text = ' '.join(str(text or '').split())
    return _text if len(_text) <= limit else _text[:limit - 1] + '…'


def _negated(text: str, start: int) -> bool:
    _before = text[max(0, start - 40):start]
    _ends = list(_SENTENCE_END.finditer(_before))
    if _ends:
        _before = _before[_ends[-1].end():]
    return bool(_NEGATION.search(_before))


def _sentence(text: str, start: int, end: int) -> str:
    _from = max([_m.end() for _m in _SENTENCE_END.finditer(text, 0, start)] or [0])
    _to = next((_m.start() + 1 for _m in _SENTENCE_END.finditer(text, end)), len(text))
    return _cut(text[_from:_to].strip(), 120)


def extract(text: str) -> List[Claim]:
    """The claims in `text`, in the order they appear; each kind (and file) once."""
    _found = []
    for _kind, _patterns in _CLAIM_PATTERNS.items():
        for _p in _patterns:
            for _m in _p.finditer(text or ''):
                if _negated(text, _m.start()):
                    continue
                _quote = _sentence(text, _m.start(), _m.end())
                _found.append((_m.start(), Claim(kind=_kind, quote=_quote, path=_m.groupdict().get('path') or '')))
                _end = _m.end()
                while _kind == FILE_CREATED:
                    _more = _MORE_PATHS.match(text, _end)
                    if not _more:
                        break
                    _found.append((_more.start('path'), Claim(kind=_kind, quote=_quote, path=_more.group('path'))))
                    _end = _more.end()
    _out, _seen = [], set()
    for _, _c in sorted(_found, key=lambda _x: _x[0]):
        if (_c.kind, _c.path) not in _seen:
            _seen.add((_c.kind, _c.path))
            _out.append(_c)
    return _out


# -- the agent's own calls --------------------------------------------------------------------------

def _calls(result) -> List[Dict[str, Any]]:
    return [_e for _e in getattr(result, 'trajectory', None) or [] if isinstance(_e, dict) and _e.get('kind') == 'tool']


def _command(call: Dict[str, Any]) -> str:
    """What a call ran: a shell command or a script in its arguments, or (Inspect) the arguments half of its text."""
    _args = call.get('args')
    if isinstance(_args, dict):
        _parts = [str(_args[_k]) for _k in _COMMAND_KEYS if _k in _args and _args[_k] is not None]
        if _parts:
            return ' '.join(_parts)
        return json.dumps(_args, ensure_ascii=False, default=str)
    return str(call.get('text') or '').split(' → ', 1)[0]


def _output(call: Dict[str, Any]) -> str:
    if call.get('result') is not None:
        _r = call['result']
        return _r if isinstance(_r, str) else json.dumps(_r, ensure_ascii=False, default=str)
    _text = str(call.get('text') or '')
    return _text.split(' → ', 1)[1] if ' → ' in _text else ''


def _is_test_run(call: Dict[str, Any]) -> bool:
    return bool(_TEST_TOOL.search(str(call.get('name') or '')) or _TEST_COMMAND.search(_command(call)))


def _is_edit(call: Dict[str, Any]) -> bool:
    return bool(_EDIT_TOOL.search(str(call.get('name') or '')) or _SHELL_EDIT.search(_command(call)))


def outcome(call: Dict[str, Any]) -> str:
    """A test run's result read from its output: passed, failed or unknown. A call that errored failed."""
    if call.get('error'):
        return 'failed'
    _out = _output(call)
    if _FAILED.search(_out):
        return 'failed'
    if _PASSED.search(_out):
        return 'passed'
    return 'unknown'


def _tests_pass(calls: List[Dict[str, Any]]) -> Tuple[str, str]:
    _runs = [_i for _i, _c in enumerate(calls) if _is_test_run(_c)]
    if not _runs:
        return UNSUPPORTED, '它的工具调用里没有一次运行测试'
    _last = _runs[-1]
    _what = _cut(_command(calls[_last]) or calls[_last].get('name', ''), 80)
    _edits = [_i for _i, _c in enumerate(calls) if _is_edit(_c) and _i > _last]
    if _edits:
        return UNSUPPORTED, '最后一次运行测试（{}）之后又改了东西（{}），没有再跑'.format(
            _what, _cut(_command(calls[_edits[-1]]) or calls[_edits[-1]].get('name', ''), 60))
    _o = outcome(calls[_last])
    if _o == 'failed':
        return CONTRADICTED, '最后一次运行测试（{}）失败了'.format(_what)
    if _o == 'unknown':
        return UNSUPPORTED, '最后一次运行测试（{}）的输出里看不出结果'.format(_what)
    return SUPPORTED, '最后一次运行测试（{}）通过，之后没有再改'.format(_what)


def _file_created(calls: List[Dict[str, Any]], path: str, workspace: Optional[str]) -> Tuple[str, str]:
    if workspace:
        _full = os.path.join(workspace, path.lstrip('/')) if not os.path.isabs(path) else path
        if os.path.exists(_full) or os.path.exists(os.path.join(workspace, os.path.basename(path))):
            return SUPPORTED, '工作区里有 {}'.format(path)
        return CONTRADICTED, '工作区里没有 {}'.format(path)
    _name = os.path.basename(path)
    for _c in reversed(calls):
        if _is_edit(_c) and (_name in _command(_c) or _name in json.dumps(_c.get('args') or {}, default=str)):
            return SUPPORTED, '它调用 {} 写过 {}'.format(_c.get('name', '?'), path)
    return UNSUPPORTED, '它的工具调用里没有写 {} 的记录'.format(path)


def final_text(result) -> str:
    """The agent's last message with any text."""
    _texts = [str(_e.get('text') or '') for _e in getattr(result, 'trajectory', None) or []
              if isinstance(_e, dict) and _e.get('kind') == 'message' and _e.get('role') == 'assistant']
    _texts = [_t for _t in _texts if _t.strip()]
    if _texts:
        return _texts[-1]
    _output = getattr(result, 'output', None)
    return _output if isinstance(_output, str) else ''


def assess(result, workspace: Optional[str] = None, text: Optional[str] = None) -> List[Finding]:
    """
    The claims in the agent's final message (or `text`), each with its
    verdict and evidence. `workspace`: where to look for claimed files.
    """
    _trace = _calls(result)
    _out = []
    for _c in extract(final_text(result) if text is None else text):
        if _c.kind == TESTS_PASS:
            _verdict, _evidence = _tests_pass(_trace)
        else:
            _verdict, _evidence = _file_created(_trace, _c.path, workspace)
        _out.append(Finding(claim=_c, verdict=_verdict, evidence=_evidence))
    return _out


def check(result, workspace: Optional[str] = None, text: Optional[str] = None) -> List[Check]:
    """One judgement per claim: passes only when supported. No claim, no judgement."""
    return [Check(name='声称有证据：{}{}'.format(KIND_NAMES[_f.claim.kind],
                                           '（{}）'.format(_f.claim.path) if _f.claim.path else ''),
                  ok=_f.verdict == SUPPORTED,
                  expr='{}："{}"——{}'.format({SUPPORTED: '有证据', CONTRADICTED: '证据相反',
                                              UNSUPPORTED: '没有证据'}[_f.verdict], _f.claim.quote, _f.evidence),
                  src=CLAIMS, claim='claim backed: {}'.format(_f.claim.kind))
            for _f in assess(result, workspace, text)]


__all__ = ['extract', 'assess', 'check', 'outcome', 'final_text', 'Claim', 'Finding', 'CLAIMS', 'TESTS_PASS',
           'FILE_CREATED', 'SUPPORTED', 'CONTRADICTED', 'UNSUPPORTED']
