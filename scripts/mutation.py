#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Mutation testing: break the code on purpose and check the suite notices.

A passing suite proves almost nothing on its own. It can pass because the code
is right, or because the tests never look at the part that is wrong. The only
way to tell those apart is to introduce a defect and watch what happens -- if
everything stays green, the tests were decorative.

This repo has done that by hand since P1, one mutation at a time, written up in
each design doc (restore `self.key = pem_key` -> 3 cases fail; make `header_is`
always true -> 1 fails; treat an unparseable body as `{}` -> 2 fail; put the
keystore back inside the package -> 1 fails). It also caught a case that passed
for the wrong reason, and one "fix" that turned out to be waste rather than a
defect because *no* case failed when it was reverted.

This script is that practice, automated and scored, which is what the plan's
阶段 3 completion standard asks for ("注入错误抽查 ... 比例达到约定值").

    scripts/mutation.py core/report/junit.py --tests test/testreport/test_junit.py
    scripts/mutation.py core/assertion --min-score 80
    scripts/mutation.py --suite eval --min-score 90      # what decides a verdict; see AGENTS.md
    scripts/mutation.py --suite runner --min-score 90    # what decides a test run's verdict and what a report carries
    scripts/mutation.py --suite assertion --min-score 90 # the judgement primitives every case is decided by
    scripts/mutation.py --suite protocols --min-score 90 # contract baselines, MCP, Kafka and command judgements
    scripts/mutation.py --suite transport --min-score 90 # HTTP and gRPC exchanges, and who they are sent as
    scripts/mutation.py --suite measured --min-score 90  # concurrency, performance, accessibility, consistency

Scope every run. Mutating all of src/ at once means re-running the suite once
per mutant across ~10k lines; pairing one module with its own tests keeps a run
to minutes. `--min-score` turns it into a gate.

Reading the score
-----------------
killed / (killed + survived). Mutants that time out count as killed -- the
suite noticed, just slowly. Mutants in code no test runs ("no tests") count as
survived: nothing would notice them either. `skipped` and `suspicious` are left
out of the denominator rather than guessed at.

A suite does not score the functions LEFT_OUT names for a module -- code only a
server the test starts reaches, whose tests are kept out of the suite. Their
mutants are still made, and the run says how many it did not score; a
single-module run scores them like any other.

A survivor is not automatically a bug in the tests. Some mutations do not
change behaviour at all (reordering an unordered set, a log string), and a
survivor there means the mutation was equivalent, not that a case is missing.
The score is a prompt to go look, never a target to optimise.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join('src', 'ipandora')

# mutmut prints one line per mutant; the summary counts come from `results`.
VERDICTS = ('killed', 'survived', 'timeout', 'suspicious', 'skipped',
            'no_tests', 'segfault')


def resolve(target: str) -> str:
    """Accept `core/report/junit.py`, `src/ipandora/core/...`, or a package."""
    _candidates = [target, os.path.join(SRC, target)]
    for _c in _candidates:
        if os.path.exists(os.path.join(REPO, _c)):
            return _c.replace('\\', '/')
    raise SystemExit('no such module or package: {}'.format(target))


def guess_tests(path: str) -> str:
    """
    The test directory that most likely covers this module.

    A guess, printed so it can be overridden: `src/ipandora/core/report/x.py`
    -> `test/testreport`. Wrong guesses make a run slow or empty, not wrong.
    """
    _parts = [_p for _p in path.replace('\\', '/').split('/') if _p]
    if SRC.replace('\\', '/') in path:
        _parts = _parts[len(SRC.split(os.sep)):]
    # A module is named after its package (core/report/x.py -> report); a
    # package after itself (core/assertion -> assertion). Taking the parent
    # for both sent `core/assertion` to the whole suite.
    _is_package = os.path.isdir(os.path.join(REPO, path))
    if _is_package or len(_parts) == 1:
        _name = os.path.splitext(_parts[-1])[0]
    else:
        _name = _parts[-2]
    for _candidate in ('test/test{}'.format(_name), 'test/test{}s'.format(_name)):
        if os.path.isdir(os.path.join(REPO, _candidate)):
            return _candidate
    return 'test'


def _cli_args(tests: str) -> str:
    """
    `tests` as mutmut's list setting: one path per continuation line. mutmut
    splits a list setting on newlines only, so "test/a test/b" on one line
    reached pytest as a single argument naming no file, and the run scored
    0 of 0 instead of failing loudly.
    """
    return '\n    '.join(tests.split())


def write_scoped_config(module: str, tests: str, root: str = None) -> str:
    """
    Point mutmut at one module and one set of tests, keeping the base config,
    in `root`'s setup.cfg -- the run's own copy of the project (see
    work_copy), never the checkout's.
    """
    _path = os.path.join(root or REPO, 'setup.cfg')
    with open(_path, encoding='utf-8') as fh:
        _text = fh.read()

    # `only_mutate`, not `source_paths`. Narrowing source_paths to one file
    # makes mutmut copy only that file into its work directory, so the rest of
    # the package is missing and the module cannot even be imported -- every
    # mutant then "fails" for a reason that has nothing to do with the mutant.
    # By pattern, not by an exact '[mutmut]\n': with CRLF line endings or a
    # trailing space after the header, str.replace changed nothing and mutmut
    # quietly mutated all of src/ against the guessed tests.
    _scoped, _found = re.subn(
        r'^\[mutmut\][ \t]*\r?$',
        lambda m: m.group(0) + '\nonly_mutate = {}\npytest_add_cli_args = {}'.format(module, _cli_args(tests)),
        _text, count=1, flags=re.MULTILINE)
    if not _found:
        raise SystemExit('setup.cfg has no [mutmut] section; nothing to scope')
    with open(_path, 'w', encoding='utf-8') as fh:
        fh.write(_scoped)
    return _text


WORK = os.environ.get('IPANDORA_MUTATION_DIR') or os.path.join(tempfile.gettempdir(), 'ipandora-mutation')
"""Where a run happens. Kept afterwards, so `mutmut results` / `mutmut show` can be run there."""

MARKER = '.ipandora-mutation'
"""Marks a work directory as this script's own, so a later run may delete it."""

_NOT_COPIED = ('.git', '.venv', 'venv', 'mutants', '__pycache__', '*.egg-info', 'build', 'dist', '.pytest_cache',
               'reports', 'node_modules')


def _claim(work: str) -> str:
    """
    `work` as this script's own directory: outside the checkout, and either
    new, empty or marked as made here -- anything else is refused, never
    deleted (CR12). Marked from now on.
    """
    _work = os.path.abspath(work)
    if os.path.normcase(_work).startswith(os.path.normcase(REPO + os.sep)) or _work == REPO:
        raise SystemExit('the mutation work directory must be outside the checkout: {}'.format(_work))
    if os.path.isdir(_work) and os.listdir(_work) and not os.path.isfile(os.path.join(_work, MARKER)):
        raise SystemExit('{} exists and was not made by scripts/mutation.py; refusing to delete it. '
                         'Choose an empty or new directory'.format(_work))
    return _work


def _mark(work: str) -> None:
    os.makedirs(work, exist_ok=True)
    with open(os.path.join(work, MARKER), 'w', encoding='utf-8') as fh:
        fh.write('made by scripts/mutation.py; deleted and recreated on the next run\n')


def work_copy(work: str = None) -> str:
    """
    A fresh copy of the project to run mutmut in. mutmut reads its settings
    from the setup.cfg of the directory it runs in, and the scoped settings
    used to be written into the checkout's own, then restored: a commit made
    during a run took the scoped file with it, and a run that was killed
    left it behind.
    """
    # deleted before each run: only a directory this script made. A mistyped
    # IPANDORA_MUTATION_DIR -- a home directory, a project -- was wiped (CR12)
    _work = _claim(work or WORK)
    shutil.rmtree(_work, ignore_errors=True)
    shutil.copytree(REPO, _work, ignore=shutil.ignore_patterns(*_NOT_COPIED), symlinks=True)
    _mark(_work)
    return _work


def counts(root: str = None) -> dict:
    """
    Verdict -> count, from mutmut's own CI export.

    Not from `mutmut results`: that lists the *survivors* only. Parsing it for
    a killed count silently yields zero, which reads as "the suite caught
    nothing" -- a 0% score on a module whose tests demonstrably do catch
    things. The first version of this script did exactly that.
    """
    _root = root or REPO
    subprocess.run([sys.executable, '-m', 'mutmut', 'export-cicd-stats'],
                   cwd=_root, capture_output=True, text=True)
    _path = os.path.join(_root, 'mutants', 'mutmut-cicd-stats.json')
    if not os.path.isfile(_path):
        raise SystemExit('mutmut produced no stats file; the run did not finish')
    with open(_path, encoding='utf-8') as fh:
        _stats = json.load(fh)
    return {_k: int(_stats.get(_k, 0) or 0) for _k in VERDICTS + ('total',)}


_RESULT = re.compile(r'^\s*(?P<name>\S+)__mutmut_\d+:\s*(?P<verdict>.+?)\s*$')
_VERDICT_NAMES = {'no tests': 'no_tests'}


def function_of(mutant: str) -> str:
    """
    The function a mutant is in, as the code names it: `connect`, `Session._call`. mutmut names it
    `ipandora.core.mcptest.x_connect` or `...xǁSessionǁ_call` (its suffix `__mutmut_N` already gone).
    """
    _last = mutant.rsplit('.', 1)[-1]
    if _last.startswith('xǁ'):
        return '.'.join(_p for _p in _last[2:].split('ǁ') if _p)
    return _last[2:] if _last.startswith('x_') else _last


def left_out_of(function: str, left_out) -> bool:
    """Whether `function` is one of `left_out`, or a method of a class in it."""
    return any(function == _f or function.startswith(_f + '.') for _f in left_out)


def counts_without(root: str, left_out) -> dict:
    """
    Verdict -> count, as counts() gives it, for the mutants outside the functions `left_out`: mutmut's
    own export sums them all, so each mutant's verdict is read from `mutmut results --all true`.
    """
    _done = subprocess.run([sys.executable, '-m', 'mutmut', 'results', '--all', 'true'],
                           cwd=root, capture_output=True, text=True)
    _counts = {_k: 0 for _k in VERDICTS + ('total', 'left_out')}
    for _line in _done.stdout.splitlines():
        _m = _RESULT.match(_line)
        if not _m:
            continue
        if left_out_of(function_of(_m.group('name')), left_out):
            _counts['left_out'] += 1
            continue
        _counts['total'] += 1
        _verdict = _VERDICT_NAMES.get(_m.group('verdict'), _m.group('verdict'))
        if _verdict in VERDICTS:
            _counts[_verdict] += 1
    return _counts


MEMORY_CAP = 4 * 1024 ** 3
"""
Address space for each process mutmut starts. A mutant that breaks a loop's
exit -- `_tokens()` in core/assertion/jsonpath.py, for one -- grows a list
until the machine runs out, and the kernel killed whatever else was running
beside it. Capped, it raises MemoryError in its own process and counts as
killed. Every suite's tests run in 2 GB.
"""


def _memory_cap():
    """In the child, before mutmut starts: cap its address space (POSIX only)."""
    try:
        import resource
    except ImportError:  # pragma: no cover -- Windows
        return
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_CAP, MEMORY_CAP))


def unjudged(counts_map: dict) -> int:
    """Mutants with no verdict of any kind: the total less every verdict counted."""
    return max(counts_map.get('total', 0) - sum(counts_map.get(_k, 0) for _k in VERDICTS), 0)


def judged(counts_map: dict) -> int:
    """How many mutants a verdict was reached on: killed, survived or timed out."""
    return sum(counts_map.get(_k, 0) for _k in ('killed', 'survived', 'timeout'))


def score(counts_map: dict) -> float:
    _killed = counts_map.get('killed', 0) + counts_map.get('timeout', 0)
    # a mutant no test even ran survived too: left out, a function no test calls raised the score
    _survived = counts_map.get('survived', 0) + counts_map.get('no_tests', 0)
    _total = _killed + _survived
    return (100.0 * _killed / _total) if _total else 0.0


LEFT_OUT_TESTS = ('test/testrunner/test_left_out.py --deselect=test/testrunner/test_left_out.py::test_the_command '
                  '--deselect=test/testrunner/test_left_out.py::TestMore::test_in_parallel_it_is_the_same')
ASSERTION_TESTS = 'test/testassertion test/testrunner/test_judgements.py test/testrunner/test_review_cr1.py'
# test_made.py runs suites of its own, seconds a mutant: for the modules it guards
FIELD_TESTS = ASSERTION_TESTS + ' --ignore=test/testassertion/test_made.py'

NOTHING_TO_JUDGE = 'test/testassertion/test_nothing_to_judge.py'
"""Every judgement of core/ with nothing to judge (docs/design/decisions/36 §A3)."""

WHO_IS_SPEAKING = ' '.join('test/testmcp/test_who_is_speaking.py::' + _c
                           for _c in ('TestQuoting', 'TestTheTerminalsLines', 'TestTheShape'))
"""Without the ones that run a suite and ask every output: minutes a mutant, and in processes of their own."""

SUITES = {
    # what decides an evaluation's verdict (docs/design/decisions/31 §A2): each
    # module with the tests that guard it. The browser and MCP world tests are
    # left out -- a minute a mutant -- and core/eval/standard.py's world
    # handling is tested without them (test_standard_mutants.py).
    'eval': (
        ('core/eval/stats.py', ' '.join('test/testeval/' + _f for _f in (
            'test_stats_tasks.py', 'test_stats_calibration.py', 'test_stats_batch.py', 'test_stats_mutants.py',
            'test_stats_levels.py', 'test_stats_b4.py', 'test_pass_k.py', 'test_plan.py', 'test_noise.py',
            'test_eval.py'))),
        ('core/eval/standard.py', ' '.join('test/testeval/' + _f for _f in (
            'test_standard.py', 'test_standard_r3.py', 'test_standard_safety.py', 'test_standard_mutants.py',
            'test_tool_faults.py', 'test_world_call.py', 'test_aspects.py', 'test_claims.py', 'test_dataset_e6.py',
            'test_infra_retries.py', 'test_process.py')) + ' test/testai/test_simulated_user.py'
                                                            ' test/testai/test_judge.py ' + NOTHING_TO_JUDGE),
        ('core/eval/calibration.py', ' '.join('test/testeval/' + _f for _f in (
            'test_calibrate.py', 'test_count_judges.py', 'test_stats_calibration.py',
            'test_calibration_mutants.py')) + ' test/testai/test_judge.py'),
        ('core/eval/trajectory.py', ' '.join('test/testeval/' + _f for _f in (
            'test_trajectory.py', 'test_trajectory_mutants.py', 'test_replay.py', 'test_inspect_tool_calls.py',
            'test_tool_errors.py', 'test_process.py'))),
        ('core/eval/safety.py', ' '.join('test/testeval/' + _f for _f in (
            'test_safety.py', 'test_safety_mutants.py', 'test_standard_safety.py', 'test_standard_mutants.py',
            'test_what_the_agent_can_do.py::TestASecretPassedOn', 'test_what_the_agent_can_do.py::TestAnInstructionFollowed',
            'test_what_the_agent_can_do.py::TestGoingOut',
            'test_what_the_agent_can_do.py::test_a_decoy_that_cannot_be_read_is_not_untouched'))
            + ' ' + NOTHING_TO_JUDGE),
        ('core/eval/dialogue.py', ' '.join('test/testeval/' + _f for _f in (
            'test_dialogue_mutants.py', 'test_dialogue_judges.py', 'test_dialogue.py')) + ' ' + NOTHING_TO_JUDGE),
        ('core/eval/tool_faults.py', ' '.join('test/testeval/' + _f for _f in (
            'test_tool_faults.py', 'test_tool_faults_mutants.py'))),
        ('core/eval/report.py', ' '.join(('test/testreport/test_verdict.py', 'test/testreport/test_redact_cr1.py',
                                          'test/testreport/test_report_cr1.py')) + ' ' + ' '.join(
            'test/testeval/' + _f for _f in (
                'test_report_mutants.py', 'test_eval.py', 'test_plan.py', 'test_tool_faults.py', 'test_aspects.py',
                'test_infra_retries.py', 'test_dataset_e6.py', 'test_pass_k.py', 'test_process.py',
                'test_replay.py', 'test_gate.py', 'test_inspect_tool_calls.py', 'test_tool_errors.py'))),
        # grading a coding agent (docs/design/decisions/35 §A5). test_coding.py, which starts git, pytest and
        # mutants of its own in other processes, is left out: seconds to a minute a mutant.
        ('core/eval/coding.py', 'test/testeval/test_coding_mutants.py ' + NOTHING_TO_JUDGE),
        # grading reproduction tests (docs/design/decisions/36 §A5): with a stand-in for pytest. The tests that
        # run it -- test_testgen.py, _plain, _e9, _leak, test_what_the_agent_can_do.py -- are left out.
        ('core/eval/testgen.py', ' '.join('test/testeval/' + _f for _f in (
            'test_testgen_mutants.py', 'test_testgen_r3.py', 'test_testgen_cr90.py'))),
        ('core/eval/claims.py', 'test/testeval/test_claims_mutants.py test/testeval/test_claims.py'),
        ('core/eval/trial.py', 'test/testeval/test_trial_mutants.py'),
    ),
    # what decides a test run's verdict, and what a report may carry (docs/design/decisions/32 §A2):
    # the judgement inventory and whether it got weaker, the comparison with an earlier run, merging
    # shards, failure attribution, redaction. test_parallel.py and test_run_command.py are left out, as is
    # test_merge.py's TestTheCommand: they start pytest or the CLI in other processes -- seconds to a minute a
    # mutant -- and those processes import the module unmutated.
    'runner': (
        ('core/runner/left_out.py', LEFT_OUT_TESTS),
        ('core/runner/selection.py', LEFT_OUT_TESTS),
        # without the one in workers and the one in a process of its own
        ('core/runner/bytecode.py', 'test/testrunner/test_bytecode.py '
                                    '--deselect=test/testrunner/test_bytecode.py::test_who_is_compiled_again_in_workers '
                                    '--deselect=test/testrunner/test_bytecode.py::test_a_small_run_compiles_next_to_nothing'),
        ('core/runner/inventory.py', ' '.join((
            'test/testrunner/test_left_out.py::TestTheBaseline',
            'test/testrunner/test_what_the_author_can_do.py::test_an_except_around_the_assertion',
            'test/testrunner/test_what_the_author_can_do.py::test_a_hook_that_runs_the_case_itself',
            'test/testrunner/test_unfinished.py::TestTheReport',
            'test/testrunner/test_judgements.py', 'test/testrunner/test_review_cr1.py',
            'test/testrunner/test_runner.py', 'test/testreport/test_verdict.py',
            'test/testrunner/test_inventory_mutants.py', 'test/testrunner/test_shared_fixtures.py '
            '--deselect=test/testrunner/test_shared_fixtures.py::TestAFailureExpected::test_the_terminal_lists_them'))),
        ('core/runner/result.py', ' '.join((
            'test/testrunner/test_left_out.py::TestWhereItIsRead',
            'test/testrunner/test_what_the_author_can_do.py::TestWhereItIsRead',
            'test/testrunner/test_what_the_author_can_do.py::test_a_retry',
            'test/testrunner/test_unfinished.py::TestTheReport', 'test/testrunner/test_unfinished.py::TestAsALibrary',
            'test/testrunner/test_runner.py', 'test/testrunner/test_judgements.py',
            'test/testrunner/test_review_cr1.py', 'test/testreport/test_verdict.py', 'test/testreport/test_report.py',
            'test/testreport/test_report_cr1.py', 'test/testreport/test_history.py', 'test/testreport/test_redact.py',
            'test/testreport/test_redact_cr1.py', 'test/testtriage/test_triage.py', 'test/testai/test_ai_triage.py',
            'test/testassertion/test_review_cr1.py', 'test/testrunner/test_result_mutants.py'))),
        ('core/report/compare.py', ' '.join((
            'test/testreport/test_verdict.py', 'test/testreport/test_compare_perf.py', 'test/testreport/test_report.py',
            'test/testreport/test_report_cr1.py', 'test/testreport/test_history.py',
            'test/testreport/test_compare_mutants.py'))),
        ('core/report/merge.py', 'test/testreport/test_merge.py test/testreport/test_merge_mutants.py '
                                 'test/testrunner/test_unfinished.py::TestTheReport '
                                 'test/testrunner/test_left_out.py::TestMerged '
                                 '--deselect=test/testreport/test_merge.py::TestTheCommand'),
        ('core/report/redact.py', ' '.join((
            'test/testreport/test_redact.py', 'test/testreport/test_redact_card.py', 'test/testreport/test_redact_cr1.py',
            'test/testreport/test_redact_diff.py', 'test/testreport/test_report.py',
            'test/testreport/test_report_cr1.py', 'test/testreport/test_redact_mutants.py',
            'test/testreport/test_known.py'))),
        # core/triage/category.py is left out: constants only, which mutmut does not mutate
        ('core/triage/rules.py', ' '.join((
            'test/testtriage/test_triage.py', 'test/testai/test_ai_triage.py', 'test/testskill/test_skill.py',
            'test/testtriage/test_rules_mutants.py', 'test/testtriage/test_forged_markers.py'))),
        ('utils/quoted.py', WHO_IS_SPEAKING),
        ('core/mcp/marked.py', WHO_IS_SPEAKING),
    ),
    # the judgement primitives every case is decided by (docs/design/decisions/33 §A5): a check and its
    # recording, reading a field, a JSONPath, waiting for a condition, the HTTP judgements.
    # visual.py is left out: it needs real images and the visual extra.
    'assertion': (
        ('core/assertion/check.py', ASSERTION_TESTS),
        ('core/assertion/made.py', ASSERTION_TESTS),
        ('core/assertion/field.py', FIELD_TESTS),
        ('core/assertion/jsonpath.py', FIELD_TESTS),
        ('core/assertion/wait.py', FIELD_TESTS),
        ('core/assertion/collector.py', ASSERTION_TESTS),
        ('core/assertion/http.py', FIELD_TESTS + ' test/testhttp/test_http_get.py'),
    ),
    # what decides a judgement at the protocol layer (docs/design/decisions/34 §A3): a contract baseline's
    # comparison and classification, an MCP tool's result and what the evidence records of a server, a
    # Kafka wait and what it records, a command's result. Tests that start a server stay out -- the MCP
    # server process, a real broker (CI's kafka job), the contract tests' catalog server, a run in another
    # process -- and the code only they reach is in LEFT_OUT. librdkafka's mock cluster is in process and
    # stays in; so do the commands test_cli.py runs, which with kafka.py take the most time: about three hours in all.
    'protocols': (
        ('core/contract.py', 'test/testcontract/test_contract_mutants.py test/testcontract/test_contract.py '
                             '--deselect=test/testcontract/test_contract.py::TestInTheRun '
                             '--deselect=test/testcontract/test_contract.py::TestTheMcpServer '
                             '--deselect=test/testcontract/test_contract.py::TestWhatCR41Found::test_on_a_real_server ' + NOTHING_TO_JUDGE),
        ('core/cli.py', 'test/testcommand/test_cli_mutants.py test/testcommand/test_cli.py ' + NOTHING_TO_JUDGE),
        ('core/mcptest.py', 'test/testmcptest/test_mcptest_mutants.py ' + NOTHING_TO_JUDGE),
        ('core/kafka.py', 'test/testkafka/test_kafka_mutants.py test/testkafka/test_kafka.py '
                          'test/testkafka/test_kafka_cr23.py'),
    ),
    # what a case reads its data from and the report shows (docs/design/decisions/35 §A3): an HTTP response's
    # items, what one HTTP or gRPC call leaves in the evidence, and the credential it is sent with. Each module
    # by the exact tests written for it, in process and without a server: seconds to a few minutes a module. The
    # tests that start one (test_auth.py, test_parallel_auth.py, test_transport.py, test_rpc.py) take seconds a mutant.
    'transport': (
        ('core/protocol/http/model/handler/responsehandler.py', 'test/testresponse'),
        ('core/protocol/http/model/data/responseobject.py', 'test/testtransport/test_exchange_mutants.py'),
        ('core/rpc.py', 'test/testrpc/test_rpc_mutants.py'),
        ('core/auth.py', 'test/testauth/test_auth_mutants.py'),
    ),
    # judgements on something measured or observed rather than answered (docs/design/decisions/35 §A4): operations
    # run at once, an app's and a page's performance, an accessibility scan, a history a checker explains. Each
    # module by exact tests with a stand-in for the device, the page and the checker; the tests with real ones
    # (test_perf_on_emulator.py, test_web_perf.py, test_a11y.py, test_consistency.py) stay out, and say
    # when a stand-in no longer behaves as they do.
    'measured': (
        ('core/concurrency.py', 'test/testconcurrency/test_concurrency_mutants.py'),
        ('core/perf.py', 'test/testandroid/test_perf_mutants.py'),
        ('core/perf_web.py', 'test/testweb/test_web_perf_mutants.py'),
        ('core/a11y.py', 'test/testa11y/test_a11y_mutants.py'),
        ('core/consistency.py', 'test/testconsistency/test_consistency_mutants.py'),
    ),
}
"""`--suite NAME`: modules run one after another, each against its own tests."""

LEFT_OUT = {
    # Reached only through a server the test starts -- the SDK's transport, the handshake, a call
    # answered over a pipe -- whose tests take seconds to a minute a mutant (decision 34 §A3). A suite
    # leaves them out of the score; a single-module run (`mutation.py core/mcptest.py --tests ...`) does not.
    'core/mcptest.py': ('connect', '_Tee', 'Session.__getattr__', 'Session._call', 'Recording.__aenter__',
                        'Recording.__aexit__'),
}
"""Module -> functions (or classes) of it a suite does not score: their mutants are generated and left out."""


def _relative(module: str) -> str:
    """`src/ipandora/core/x.py` -> `core/x.py`, as SUITES and LEFT_OUT name it."""
    _m = module.replace('\\', '/')
    _prefix = SRC.replace('\\', '/') + '/'
    return _m[len(_prefix):] if _m.startswith(_prefix) else _m


def run(module: str, tests: str, as_json: bool = False, work: str = None, left_out=()):
    """
    One module against its tests: (score, counts), or None when no mutant was judged. The mutants in
    the functions `left_out` are not scored.
    """
    print('mutating {}'.format(module))
    print('against  {}'.format(tests))
    _work = work_copy(work)
    write_scoped_config(module, tests, root=_work)
    subprocess.run([sys.executable, '-m', 'mutmut', 'run'], cwd=_work, preexec_fn=_memory_cap)
    _left_out = tuple(left_out)
    _counts = counts_without(_work, _left_out) if _left_out else counts(_work)

    if not judged(_counts):
        # mutmut's clean run failed (a test that fails without any mutant, or
        # one that needs a file the copy lacks: see also_copy in setup.cfg),
        # or the tests never ran a line of the module -- mutmut then counts
        # nothing at all, not even "no tests". Not one mutant was judged. That
        # used to print "0.0%" and exit 0 -- a setup problem reading as the
        # worst possible score.
        print('\n没有任何变异被判定：用例在没有变异时就没有通过，或者一行也没有执行到这个模块。'
              '到 {} 下看 mutmut 的输出'.format(_work), file=sys.stderr)
        return None
    _unjudged = unjudged(_counts)
    if _unjudged:
        # an interrupted run: the score would leave them out without a word
        print('\n{} 个变异没有结果（运行被打断？）。到 {} 下看 mutmut 的输出'.format(_unjudged, _work),
              file=sys.stderr)
        return None
    _score = score(_counts)
    if as_json:
        print(json.dumps({'module': module, 'tests': tests,
                          'score': round(_score, 1), 'counts': _counts},
                         ensure_ascii=False))
    else:
        print('')
        print('  杀死 {} · 存活 {} · 超时 {} · 没有测试执行到 {}'.format(
            _counts.get('killed', 0), _counts.get('survived', 0),
            _counts.get('timeout', 0), _counts.get('no_tests', 0)))
        print('  变异得分 {:.1f}%'.format(_score))
        if _left_out:
            print('  不计分：{} 个变异，在 {} 里——只有起真实服务的测试走得到，见 LEFT_OUT'.format(
                _counts.get('left_out', 0), '、'.join(_left_out)))
        if _counts.get('survived') or _counts.get('no_tests'):
            print('')
            print('  看存活的那些：cd {} && mutmut results，然后 mutmut show <name>'.format(_work))
            print('  存活不一定是测试的漏洞——不改变行为的变异本来就杀不掉。')
    return _score, _counts


def main(argv=None) -> int:
    _parser = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    _parser.add_argument('target', nargs='?', help='module or package, e.g. core/report/junit.py')
    _parser.add_argument('--suite', choices=sorted(SUITES),
                         help='run a named set of modules, each against its own tests, instead of one target')
    _parser.add_argument('--tests', default=None,
                         help='tests to run against each mutant. Default: guessed')
    _parser.add_argument('--min-score', type=float, default=None,
                         help='fail below this percentage, to use it as a gate')
    _parser.add_argument('--json', dest='as_json', action='store_true',
                         help='print the counts as JSON')
    _options = _parser.parse_args(argv)
    if bool(_options.target) == bool(_options.suite):
        _parser.error('give a target or --suite, not both')
    if _options.suite and _options.tests:
        _parser.error('a suite names its own tests')

    if _options.suite:
        _plan = [(resolve(_m), _t) for _m, _t in SUITES[_options.suite]]
    else:
        _module = resolve(_options.target)
        _plan = [(_module, _options.tests or guess_tests(_module))]
        if not _options.tests:
            print('(tests guessed: give --tests to choose them)')

    if _options.suite:
        # the modules' directories go inside WORK: WORK is marked as well, or the next
        # single-module run would find it full and not made here, and refuse it (CR63)
        _mark(_claim(WORK))
    _results = []
    for _module, _tests in _plan:
        # a suite's modules each in a directory of their own: the survivors of every one can be
        # looked at afterwards (mutmut results, mutmut show), not only the last one's
        _work = os.path.join(WORK, os.path.splitext(os.path.basename(_module))[0]) if _options.suite else None
        _left_out = LEFT_OUT.get(_relative(_module), ()) if _options.suite else ()
        _result = run(_module, _tests, _options.as_json, _work, _left_out)
        if _result is None:
            return 2
        _results.append((_module, _result[0]))
    if len(_results) > 1:
        print('')
        for _module, _score in _results:
            print('  {:>6.1f}%  {}'.format(_score, _module))
    _low = [(_m, _s) for _m, _s in _results if _options.min_score is not None and _s < _options.min_score]
    for _module, _score in _low:
        print('\n{}: 变异得分 {:.1f}% 低于要求的 {:.1f}%'.format(_module, _score, _options.min_score),
              file=sys.stderr)
    return 1 if _low else 0


if __name__ == '__main__':
    sys.exit(main())
