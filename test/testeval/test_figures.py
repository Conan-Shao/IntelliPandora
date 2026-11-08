# -*- coding: utf-8 -*-
"""
@File  : test_figures.py
@Time  : 2026-11-08

The report's figures (core/eval/figures.py): drawn from the numbers of
`eval table` and nothing else -- a bar is as long as its rate, a whisker
spans its interval, every number printed is the table's -- in plain SVG.
"""
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from ipandora.core.eval import figures, tables, testgen

NS = {'s': 'http://www.w3.org/2000/svg'}


def rows(config, outcomes, reason=testgen.NOT_REPRODUCED, usd=0.1, tokens=None):
    """Records of one configuration: task -> list of successes."""
    _out = []
    for _task, _runs in outcomes.items():
        for _i, _ok in enumerate(_runs):
            _r = {'task': _task, 'config': config, 'run_id': '{}-{}'.format(_task, _i), 'attempt': 1,
                  'success': _ok, 'reason': '' if _ok else reason, 'checks': []}
            if usd is not None:
                _r['usd'] = usd
            if tokens is not None:
                _r['tokens_in'], _r['tokens_out'] = tokens
            _out.append(_r)
    return _out


def xs(d):
    """Every x coordinate a path visits: pairs x,y and horizontal moves H x."""
    return [float(_x) for _x, _ in re.findall(r'([\d.]+),([\d.]+)', d)] + \
        [float(_x) for _x in re.findall(r'H([\d.]+)', d)]


def parsed(svg):
    return ET.fromstring(svg)


def texts(svg):
    return [''.join(_t.itertext()) for _t in parsed(svg).iter('{http://www.w3.org/2000/svg}text')]


RECORDS = rows('alpha', {'t1': [True, True], 't2': [True, False], 't3': [False, False]}, usd=0.2) + \
    rows('beta', {'t1': [True, True], 't2': [True, True], 't3': [True, False]}, usd=0.5,
         reason=testgen.ZERO_ASSERTION)


class TestSuccess:

    def test_bars_and_whiskers_are_the_tables_numbers(self):
        _main = tables.main(RECORDS)
        _svg = figures.success(_main, plot_width=400)
        _x0 = None
        for _row in _main:
            _bar = next(_p for _p in parsed(_svg).iter('{http://www.w3.org/2000/svg}path')
                        if _p.get('class') == 'mark' and _row['config'] in _p.find('s:title', NS).text)
            _xs = xs(_bar.get('d'))
            _x0 = min(_xs)
            assert max(_xs) - _x0 == pytest.approx(_row['success_rate'] * 400, abs=0.2)
            _whisker = next(_p for _p in parsed(_svg).iter('{http://www.w3.org/2000/svg}path')
                            if _p.get('class') == 'whisker' and _row['config'] in _p.find('s:title', NS).text)
            _wx = xs(_whisker.get('d'))
            assert min(_wx) - _x0 == pytest.approx(_row['low'] * 400, abs=0.2)
            assert max(_wx) - _x0 == pytest.approx(_row['high'] * 400, abs=0.2)
            assert '{:.0f}% （{:.0f}% – {:.0f}%）'.format(100 * _row['success_rate'], 100 * _row['low'],
                                                       100 * _row['high']) in texts(_svg)

    def test_plain_self_contained_svg(self):
        _svg = figures.success(tables.main(RECORDS))
        _root = parsed(_svg)
        assert _root.get('role') == 'img' and _root.find('s:title', NS).text == '成功率'
        assert 'alpha' in _root.find('s:desc', NS).text
        assert '<script' not in _svg and 'href' not in _svg and '@import' not in _svg
        assert 'prefers-color-scheme: dark' in _svg                       # its own dark steps
        assert figures.success(tables.main(RECORDS)) == _svg               # the same records, the same bytes

    def test_names_cannot_break_the_markup(self):
        _svg = figures.success(tables.main(rows('<a href="x">&', {'t': [True]})))
        assert '<a href' not in _svg and '&lt;a href=&quot;x&quot;&gt;&amp;' in _svg
        parsed(_svg)

    def test_a_configuration_with_no_decided_run_is_named_not_drawn(self):
        # CR24: it was left out without a word; the table lists it, the figure must say why it is missing
        _main = tables.main(RECORDS + [{'task': 't1', 'config': 'broken', 'success': None}])
        _svg = figures.success(_main)
        assert not any('broken' in (_p.findtext('s:title', '', NS)) for _p in parsed(_svg).iter(
            '{http://www.w3.org/2000/svg}path'))
        assert '没有一次有结论的运行，未画出：broken' in texts(_svg)
        assert '未画出' not in ''.join(texts(figures.success(tables.main(RECORDS))))


class TestCost:

    def test_points_at_their_cost_and_rate(self):
        _main, _cost = tables.main(RECORDS), tables.cost(RECORDS)
        _svg = figures.cost(_main, _cost, plot=400)
        _circles = {_c.find('s:title', NS).text.split('：')[0]: _c
                    for _c in parsed(_svg).iter('{http://www.w3.org/2000/svg}circle')}
        assert set(_circles) == {'alpha', 'beta'}
        # cheaper is left, better is up
        assert float(_circles['alpha'].get('cx')) < float(_circles['beta'].get('cx'))
        assert float(_circles['alpha'].get('cy')) > float(_circles['beta'].get('cy'))
        _beta = next(_r for _r in _main if _r['config'] == 'beta')
        _alpha = next(_r for _r in _main if _r['config'] == 'alpha')
        _dy = float(_circles['alpha'].get('cy')) - float(_circles['beta'].get('cy'))
        assert _dy == pytest.approx((_beta['success_rate'] - _alpha['success_rate']) * 400, abs=0.2)
        assert '每次运行的平均花费（美元）' in texts(_svg)
        assert '每次运行平均 $0.50' in _circles['beta'].find('s:title', NS).text

    def test_tokens_when_no_run_reported_money(self):
        _records = rows('alpha', {'t': [True, False]}, usd=None, tokens=(1000, 200))
        _svg = figures.cost(tables.main(_records), tables.cost(_records))
        assert '每次运行的平均 token（输入 + 输出）' in texts(_svg)
        assert '1,200 tokens' in next(parsed(_svg).iter('{http://www.w3.org/2000/svg}circle')).find('s:title', NS).text

    def test_a_configuration_without_cost_is_named_not_drawn(self):
        _records = RECORDS + rows('gamma', {'t1': [True]}, usd=None)
        _svg = figures.cost(tables.main(_records), tables.cost(_records))
        assert len(list(parsed(_svg).iter('{http://www.w3.org/2000/svg}circle'))) == 2
        assert any('没有花费数据，未画出：gamma' in _t for _t in texts(_svg))

    def test_labels_of_close_points_do_not_overlap(self):
        _records = rows('one', {'t': [True, False]}, usd=0.1) + rows('two', {'t': [False, True]}, usd=0.11)
        _svg = figures.cost(tables.main(_records), tables.cost(_records))
        _ys = sorted(float(_t.get('y')) for _t in parsed(_svg).iter('{http://www.w3.org/2000/svg}text')
                     if _t.get('class') == 'halo')
        assert len(_ys) == 2 and _ys[1] - _ys[0] >= 16

    def test_axis_steps(self):
        assert figures._nice(0.37) == (0.4, pytest.approx([0, 0.1, 0.2, 0.3, 0.4]))
        assert figures._nice(0)[0] == 1.0
        assert figures._money(0.2, 'usd', 0.1) == '$0.20' and figures._money(0.004, 'usd', 0.001) == '$0.004'
        assert figures._spread([10, 12, 100]) == [10, 26, 100]


class TestFailures:

    def test_one_panel_per_configuration_over_the_reasons_that_occurred(self):
        _reasons = tables.reasons(RECORDS)
        _svg = figures.failures(_reasons, panel=200)
        _labels = texts(_svg)
        assert testgen.REASONS[testgen.NOT_REPRODUCED] in _labels and testgen.REASONS[testgen.ZERO_ASSERTION] in _labels
        assert testgen.REASONS[testgen.FLAKY] not in _labels              # no run failed for it
        assert 'alpha 失败 3 / 6 次' in _labels and 'beta 失败 1 / 6 次' in _labels
        # alpha's 3 failures are all "not reproduced": a full-width bar, 3 (100%)
        _bar = next(_p for _p in parsed(_svg).iter('{http://www.w3.org/2000/svg}path') if _p.get('class') == 'mark'
                    and _p.find('s:title', NS).text.startswith('alpha：' + testgen.REASONS[testgen.NOT_REPRODUCED]))
        _xs = xs(_bar.get('d'))
        assert max(_xs) - min(_xs) == pytest.approx(200, abs=0.2)
        assert '3（100%）' in _labels

    def test_nothing_failed(self):
        _svg = figures.failures(tables.reasons(rows('alpha', {'t': [True]})))
        assert '没有失败的运行' in texts(_svg)


def test_figures_and_the_command(tmp_path):
    _svgs = figures.figures(RECORDS)
    assert sorted(_svgs) == ['cost', 'failures', 'success']
    _plain = [dict(_r, reason=None) for _r in RECORDS]
    for _r in _plain:
        del _r['reason']
    assert sorted(figures.figures(_plain)) == ['cost', 'success']        # not test generation: no reasons
    _file = tmp_path / 'records.jsonl'
    _file.write_text('\n'.join(json.dumps(_r) for _r in RECORDS), encoding='utf-8')
    _done = subprocess.run([sys.executable, '-m', 'ipandora.run', 'eval', 'figures', str(_file), '-o',
                            str(tmp_path / 'figs')], capture_output=True, text=True)
    assert _done.returncode == 0, _done.stderr
    assert sorted(_p.name for _p in (tmp_path / 'figs').iterdir()) == ['cost.svg', 'failures.svg', 'success.svg']
    assert (tmp_path / 'figs' / 'success.svg').read_text(encoding='utf-8') == _svgs['success']


# -- CR24 (docs/design/reviews/24-CR24.md) -------------------------------------------------------

class TestCR24:

    @pytest.mark.parametrize('top', [0.09, 0.0011, 0.009, 0.37, 3.3, 0.00004])
    def test_every_money_tick_reads_its_position(self, top):
        # 0.025 was printed "$0.03" and 0.075 "$0.08"; at 0.0005 and 0.001 both read "$0.001"
        _max, _ticks = figures._nice(top)
        _labels = [figures._money(_t, 'usd', _ticks[1]) for _t in _ticks]
        assert len(set(_labels)) == len(_labels)
        for _t, _l in zip(_ticks, _labels):
            assert float(_l.lstrip('$')) == pytest.approx(_t, abs=1e-12)

    def test_token_ticks_are_exact_too(self):
        _max, _ticks = figures._nice(9)                      # steps of 2.5
        assert [figures._money(_t, 'tokens', _ticks[1]) for _t in _ticks] == ['0.0', '2.5', '5.0', '7.5', '10.0']
        assert figures._money(1200, 'tokens') == '1,200'

    def test_a_cost_under_a_cent_keeps_two_significant_figures(self):
        assert figures._money(0.0004, 'usd') == '$0.00040'
        assert figures._money(0.0123, 'usd') == '$0.01' and figures._money(0, 'usd') == '$0.00'

    def test_labels_stay_inside_the_plot(self):
        # two configurations at 0%: the second label went to the bottom + 16, onto the axis' tick labels
        assert figures._spread([400.0, 400.0], low=48, high=400) == [384.0, 400.0]
        assert figures._spread([400.0, 400.0, 100.0], low=48, high=400) == [384.0, 400.0, 100.0]
        assert figures._spread([10.0, 10.0], low=48, high=400) == [48.0, 64.0]
        _records = rows('one', {'t': [False]}, usd=0.1) + rows('two', {'t': [False]}, usd=0.12)
        _svg = figures.cost(tables.main(_records), tables.cost(_records), plot=360)
        _bottom = 48 + 360
        _ys = [float(_t.get('y')) for _t in parsed(_svg).iter('{http://www.w3.org/2000/svg}text')
               if _t.get('class') == 'halo']
        assert len(_ys) == 2 and max(_ys) <= _bottom and abs(_ys[0] - _ys[1]) >= 16

    def test_tokens_without_money_are_not_called_no_cost_data(self):
        _records = RECORDS + rows('gamma', {'t1': [True]}, usd=None, tokens=(1000, 200))
        _svg = figures.cost(tables.main(_records), tables.cost(_records))
        _note = next(_t for _t in texts(_svg) if '未画出' in _t)
        assert '只有 token 数、没有美元花费，未画出：gamma' in _note and '没有花费数据' not in _note

    def test_the_command_removes_a_figure_these_records_do_not_make(self, tmp_path):
        _out = tmp_path / 'figs'
        _out.mkdir()
        (_out / 'failures.svg').write_text('<svg>from an earlier test-generation run</svg>', encoding='utf-8')
        (_out / 'other.svg').write_text('<svg>not ours</svg>', encoding='utf-8')
        _plain = [{_k: _v for _k, _v in _r.items() if _k != 'reason'} for _r in RECORDS]
        _file = tmp_path / 'records.jsonl'
        _file.write_text('\n'.join(json.dumps(_r) for _r in _plain), encoding='utf-8')
        _done = subprocess.run([sys.executable, '-m', 'ipandora.run', 'eval', 'figures', str(_file), '-o', str(_out)],
                               capture_output=True, text=True)
        assert _done.returncode == 0, _done.stderr
        assert sorted(_p.name for _p in _out.iterdir()) == ['cost.svg', 'other.svg', 'success.svg']
        assert 'removed failures.svg' in _done.stdout
