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


# -- R5: mutation testing of figures.py -------------------------------------------------------------
# The tests above check the numbers; these check that each one is drawn where it belongs, inside the
# figure, in markup a viewer reads the same way.

SVG = '{http://www.w3.org/2000/svg}'
TAGS = {'svg', 'title', 'desc', 'style', 'rect', 'text', 'tspan', 'path', 'line', 'circle'}


def points(d):
    """Every (x, y) an absolute path visits: M/L/Q pairs, H and V moves."""
    _out, _x, _y = [], 0.0, 0.0
    for _cmd, _args in re.findall(r'([A-Za-z])([^A-Za-z]*)', d):
        assert _cmd in 'MLHVQZ', 'relative or unknown path command {!r} in {!r}'.format(_cmd, d)
        _nums = [float(_n) for _n in re.findall(r'-?[\d.]+', _args)]
        if _cmd == 'H':
            _x = _nums[0]
        elif _cmd == 'V':
            _y = _nums[0]
        elif _cmd in 'MLQ':
            _x, _y = _nums[-2], _nums[-1]
            _out += list(zip(_nums[0::2], _nums[1::2]))[:-1]
        if _cmd != 'Z':
            _out.append((_x, _y))
    return _out


def well_formed(svg):
    """The root, then every element: known tags only, no stray text, every coordinate inside the figure."""
    _root = parsed(svg)
    _w, _h = float(_root.get('width')), float(_root.get('height'))
    assert _root.get('viewBox') == '0 0 {:g} {:g}'.format(_w, _h)
    assert not (_root.text or '').strip()
    for _el in _root.iter():
        _tag = _el.tag.replace(SVG, '')
        assert _tag in TAGS, _tag
        if _el in list(_root):
            assert not (_el.tail or '').strip(), 'text outside any element: {!r}'.format(_el.tail)
        _xy = []
        if _tag == 'path':
            _xy = points(_el.get('d'))
        elif _tag in ('text', 'circle'):
            _xy = [(float(_el.get('x') or _el.get('cx')), float(_el.get('y') or _el.get('cy')))]
        elif _tag == 'line':
            _xy = [(float(_el.get('x1')), float(_el.get('y1'))), (float(_el.get('x2')), float(_el.get('y2')))]
        for _x, _y in _xy:
            assert 0 <= _x <= _w and 0 <= _y <= _h, '{} at ({}, {}) outside {}x{}'.format(_tag, _x, _y, _w, _h)
        if _tag in ('circle',) or _el.get('class') in ('mark', 'whisker'):
            assert (_el.findtext(SVG + 'title') or '').strip(), 'a mark without its hover text'
    return _root


def by_class(root, tag, cls):
    return [_e for _e in root.iter(SVG + tag) if _e.get('class') == cls]


SCENARIOS = {
    'two': RECORDS,
    'one': rows('solo', {'t1': [True, False]}),
    'zeros': rows('one', {'t': [False]}, usd=0.1) + rows('two', {'t': [False]}, usd=0.12),
    'undecided': RECORDS + [{'task': 't1', 'config': 'broken', 'success': None}],
    'tokens': rows('alpha', {'t': [True, False]}, usd=None, tokens=(1000, 200)),
    'many': sum((rows('c{}'.format(_i), {'t1': [_i % 2 == 0], 't2': [True]}, usd=0.01 * (_i + 1),
                      reason=list(testgen.REASONS)[_i % len(testgen.REASONS)]) for _i in range(6)), []),
}


class TestR5:

    @pytest.mark.parametrize('name', sorted(SCENARIOS))
    def test_every_figure_is_well_formed(self, name):
        for _svg in figures.figures(SCENARIOS[name]).values():
            well_formed(_svg)

    def test_success_rows_line_up_and_the_numbers_follow_the_whisker(self):
        _main = tables.main(RECORDS)
        _root = well_formed(figures.success(_main, plot_width=400))
        _x0 = float(by_class(_root, 'line', 'axis')[0].get('x1'))
        for _row in _main:
            _bar = next(_p for _p in by_class(_root, 'path', 'mark') if _row['config'] in _p.findtext(SVG + 'title'))
            _pts = points(_bar.get('d'))
            _mid = (min(_y for _, _y in _pts) + max(_y for _, _y in _pts)) / 2
            assert min(_x for _x, _ in _pts) == pytest.approx(_x0)
            _name = next(_t for _t in _root.iter(SVG + 'text') if _t.text == _row['config'])
            assert float(_name.get('y')) == pytest.approx(_mid) and float(_name.get('x')) == figures.LEFT
            _value = next(_t for _t in _root.iter(SVG + 'text') if (_t.text or '').startswith(
                '{:.0f}%'.format(100 * _row['success_rate'])) and _t.find(SVG + 'tspan') is not None
                and abs(float(_t.get('y')) - _mid) < 0.05)
            _whisker = next(_p for _p in by_class(_root, 'path', 'whisker') if _row['config'] in _p.findtext(SVG + 'title'))
            _wx = [_x for _x, _ in points(_whisker.get('d'))]
            assert float(_value.get('x')) == pytest.approx(max(max(_wx), max(_x for _x, _ in _pts)) + 8, abs=0.06)
            assert all(abs(_y - _mid) <= 6.05 for _, _y in points(_whisker.get('d')))
            # the hover text carries the interval and counts
            assert '95% 区间 {:.1f}% – {:.1f}%，{} 道题，{} 次有结论的运行'.format(
                100 * _row['low'], 100 * _row['high'], _row['tasks'], _row['decided']) in _bar.findtext(SVG + 'title')

    def test_a_row_without_an_interval_has_no_whisker(self):
        _main = [{'config': 'x', 'success_rate': 0.5, 'low': None, 'high': 0.9, 'tasks': 1, 'decided': 2}]
        _root = well_formed(figures.success(_main))
        assert not by_class(_root, 'path', 'whisker')
        assert '50% （— – 90%）' in texts(figures.success(_main))

    def test_cost_points_whiskers_and_axes_sit_at_their_values(self):
        _main, _cost = tables.main(RECORDS), tables.cost(RECORDS)
        _root = well_formed(figures.cost(_main, _cost, plot=400))
        _axis = points(by_class(_root, 'path', 'axis')[0].get('d'))
        (_x0, _top), (_, _bottom), (_right, _) = _axis
        assert _bottom - _top == 400 and _right - _x0 == 400
        _xmax, _xticks = figures._nice(max(_c['usd'] for _c in _cost) * 1.1)
        # x tick labels read their position, y tick labels theirs
        _xlabels = {_t.text: float(_t.get('x')) for _t in _root.iter(SVG + 'text') if
                    (_t.text or '').startswith('$') and float(_t.get('y')) == _bottom + 16}
        assert len(_xlabels) == len(_xticks)
        for _text, _x in _xlabels.items():
            assert _x == pytest.approx(_x0 + float(_text[1:]) / _xmax * 400, abs=0.06)
        _ylabels = [_t for _t in by_class(_root, 'text', 'muted') if _t.get('text-anchor') == 'end']
        assert [_t.text for _t in _ylabels] == ['0%', '25%', '50%', '75%', '100%']
        for _t in _ylabels:
            assert float(_t.get('y')) == pytest.approx(_bottom - float(_t.text[:-1]) / 100 * 400)
            assert float(_t.get('x')) == _x0 - 6
        _grid = by_class(_root, 'line', 'grid')[:5]
        assert [float(_g.get('y1')) for _g in _grid] == [pytest.approx(_bottom - _s * 400) for _s in (0, .25, .5, .75, 1)]
        assert all(float(_g.get('x2')) == _x0 + 400 for _g in _grid)
        for _row in _main:
            _c = next(_c for _c in _cost if _c['config'] == _row['config'])
            _dot = next(_d for _d in _root.iter(SVG + 'circle') if _d.findtext(SVG + 'title').startswith(_row['config']))
            _cx, _cy = float(_dot.get('cx')), float(_dot.get('cy'))
            assert _cx == pytest.approx(_x0 + _c['usd'] / _xmax * 400, abs=0.06)
            assert _cy == pytest.approx(_bottom - _row['success_rate'] * 400, abs=0.06)
            _whisker = next(_p for _p in by_class(_root, 'path', 'whisker') if _p.findtext(SVG + 'title').startswith(_row['config']))
            _wp = points(_whisker.get('d'))
            assert {round(_y, 1) for _, _y in _wp} == {round(_bottom - _row['low'] * 400, 1), round(_bottom - _row['high'] * 400, 1)}
            assert {round(_x, 1) for _x, _ in _wp} == {round(_cx - 5, 1), round(_cx, 1), round(_cx + 5, 1)}
            assert '成功率 {:.1f}%（{:.1f}% – {:.1f}%）'.format(100 * _row['success_rate'], 100 * _row['low'],
                                                            100 * _row['high']) in _dot.findtext(SVG + 'title')
            _label = next(_t for _t in by_class(_root, 'text', 'halo') if _t.text == _row['config'])
            assert float(_label.get('x')) == pytest.approx(_cx + 14, abs=0.06)
        _axis_title = next(_t for _t in _root.iter(SVG + 'text') if _t.text == '每次运行的平均花费（美元）')
        assert float(_axis_title.get('x')) == _x0 + 200 and float(_axis_title.get('y')) == _bottom + 36

    def test_a_label_moved_off_its_point_is_joined_to_it(self):
        _root = well_formed(figures.cost(tables.main(SCENARIOS['zeros']), tables.cost(SCENARIOS['zeros'])))
        _dots = list(_root.iter(SVG + 'circle'))
        _leaders = [_l for _l in by_class(_root, 'line', 'grid') if float(_l.get('x2')) - float(_l.get('x1')) == 5]
        assert len(_leaders) == 1                               # one label stayed on its point, one moved
        _l = _leaders[0]
        _dot = next(_d for _d in _dots if float(_d.get('cx')) + 7 == pytest.approx(float(_l.get('x1')), abs=0.06))
        assert float(_l.get('y1')) == float(_dot.get('cy'))
        _label = next(_t for _t in by_class(_root, 'text', 'halo') if float(_t.get('y')) == float(_l.get('y2')))
        assert float(_label.get('x')) == pytest.approx(float(_l.get('x2')) + 2, abs=0.06)

    def test_only_one_token_kind_still_counts_as_tokens(self):
        _records = RECORDS + [dict(_r, tokens_in=500) for _r in rows('gamma', {'t1': [True]}, usd=None)]
        _svg = figures.cost(tables.main(_records), tables.cost(_records))
        assert any('只有 token 数、没有美元花费，未画出：gamma' in _t for _t in texts(_svg))

    def test_failure_panels_line_up_and_do_not_overlap(self):
        _reasons = tables.reasons(RECORDS)
        _root = well_formed(figures.failures(_reasons, panel=200))
        _shown = [_k for _k in testgen.REASONS if any(_r.get(_k) for _r in _reasons)]
        _rows = {testgen.REASONS[_k]: float(_t.get('y')) for _k in _shown for _t in _root.iter(SVG + 'text')
                 if _t.text == testgen.REASONS[_k]}
        assert len(_rows) == len(_shown) == 2
        _axes = by_class(_root, 'line', 'axis')
        assert len(_axes) == 2 and float(_axes[1].get('x1')) - float(_axes[0].get('x1')) == 200 + 64
        for _p, _r in enumerate(_reasons):
            _x0 = float(_axes[_p].get('x1'))
            _head = next(_t for _t in _root.iter(SVG + 'text') if _t.text == _r['config'] + ' ')
            assert float(_head.get('x')) == _x0
            _failed = _r['runs'] - _r['succeeded']
            for _k in _shown:
                _label, _y = testgen.REASONS[_k], _rows[testgen.REASONS[_k]]
                _count = next(_t for _t in by_class(_root, 'text', 'muted') if abs(float(_t.get('y')) - _y) < 0.05
                              and _x0 <= float(_t.get('x')) < _x0 + 200 + 64)
                _n = _r[_k]
                _bars = [_b for _b in by_class(_root, 'path', 'mark')
                         if _b.findtext(SVG + 'title').startswith('{}：{}'.format(_r['config'], _label))]
                if _n:
                    _pts = points(_bars[0].get('d'))
                    assert (min(_y2 for _, _y2 in _pts) + max(_y2 for _, _y2 in _pts)) / 2 == pytest.approx(_y)
                    _end = max(_x for _x, _ in _pts)
                    assert _end - _x0 == pytest.approx(_n / _failed * 200, abs=0.06)
                    assert float(_count.get('x')) == pytest.approx(_end + 6, abs=0.06)
                    assert _count.text == '{}（{:.0f}%）'.format(_n, 100 * _n / _failed)
                    assert _bars[0].findtext(SVG + 'title') == '{}：{} {} 次，占失败的 {:.1f}%'.format(
                        _r['config'], _label, _n, 100 * _n / _failed)
                else:
                    assert not _bars and _count.text == '0' and float(_count.get('x')) == _x0 + 6
        assert parsed(figures.failures(_reasons)).findtext(SVG + 'desc') == (
            '每个配置失败运行的原因分布：alpha {} 3；beta {} 1'.format(
                testgen.REASONS[testgen.NOT_REPRODUCED], testgen.REASONS[testgen.ZERO_ASSERTION]))

    def test_nothing_failed_is_said_inside_the_figure(self):
        _root = well_formed(figures.failures(tables.reasons(rows('alpha', {'t': [True]}))))
        _note = next(_t for _t in _root.iter(SVG + 'text') if _t.text == '没有失败的运行')
        assert float(_note.get('x')) == figures.LEFT and float(_note.get('y')) == 72 + 12

    @pytest.mark.parametrize('top, step, ticks', [
        (4, 1, 4), (0.4, 0.1, 4), (0.37, 0.1, 4), (9, 2.5, 4), (4.4, 2, 3), (1, 0.25, 4), (51, 20, 3)])
    def test_axis_steps_are_1_2_2_5_or_5(self, top, step, ticks):
        _max, _t = figures._nice(top)
        assert _t[1] == pytest.approx(step) and len(_t) == ticks + 1 and _max >= top
        assert _t == pytest.approx([_i * step for _i in range(ticks + 1)])

    def test_small_helpers(self):
        assert figures._nice(0) == (1.0, [0.0, 0.25, 0.5, 0.75, 1.0])
        assert figures._decimals(0.1234567891) == 6 and figures._decimals(0.25, 2) == 2 and figures._decimals(0.125) == 3
        assert figures._money(0.01, 'usd') == '$0.01' and figures._money(0.0099, 'usd') == '$0.0099'
        assert figures._money(0.0000001234, 'usd') == '$0.000000'
        assert figures._spread([0.0, 16.0]) == [0.0, 16.0]           # exactly a gap apart: left alone
        assert figures._spread([48.0, 64.0], low=48) == [48.0, 64.0]
        assert figures._pct(None) == '—' and figures._pct(0.123, 1) == '12.3%'
        assert figures._label_width(['ab']) == 80 and figures._label_width(['中' * 10]) == 142
        assert figures._label_width(['a' * 20]) == 162 and figures._label_width(['中' * 40]) == 260
        assert figures._label_width([]) == 80
        # a bar narrower than its rounding: the corner radius shrinks to half the width
        assert figures._bar(10, 20, 2, 18, 't').startswith(
            '<path class="mark" d="M10.0,20.0 H11.0 Q12.0,20.0 12.0,21.0 V37.0 Q12.0,38.0 11.0,38.0 H10.0 Z">')
        assert figures._bar(0, 0, 100, 6, 't').split('"')[3] == 'M0.0,0.0 H97.0 Q100.0,0.0 100.0,3.0 V3.0 Q100.0,6.0 97.0,6.0 H0.0 Z'
        assert figures._bar(0, 0, 0, 10, 't') == ''

    def test_the_failures_figure_is_drawn(self):
        _svgs = figures.figures(RECORDS)
        assert parsed(_svgs['failures']).findtext(SVG + 'title') == '失败原因'
        assert figures.figures(RECORDS, k=1) == _svgs                          # k changes no figure

    def test_a_configuration_with_no_failure_has_an_empty_panel(self):
        _reasons = tables.reasons(rows('alpha', {'t': [False]}) + rows('perfect', {'t': [True, True]}))
        _root = well_formed(figures.failures(_reasons, panel=200))
        assert [_b.findtext(SVG + 'title').split('：')[0] for _b in by_class(_root, 'path', 'mark')] == ['alpha']
        assert 'perfect 失败 0 / 2 次' in texts(figures.failures(_reasons))

    def test_cost_texts_say_what_is_drawn(self):
        _main, _cost = tables.main(RECORDS), tables.cost(RECORDS)
        _svg = figures.cost(_main, _cost)
        _root = parsed(_svg)
        assert _root.findtext(SVG + 'title') == '花费与成功率'
        assert _root.findtext(SVG + 'desc') == '每个配置一个点：alpha $0.20 / 50%；beta $0.50 / 83%'
        assert '纵轴：成功率，须线为 95% 区间。左上方又便宜又好' in texts(_svg)
        _beta = next(_d for _d in _root.iter(SVG + 'circle') if _d.findtext(SVG + 'title').startswith('beta'))
        assert _beta.findtext(SVG + 'title').startswith('beta：每次运行平均 $0.50，成功率 ')
        _tokens = SCENARIOS['tokens']
        _t = parsed(figures.cost(tables.main(_tokens), tables.cost(_tokens)))
        assert next(_t.iter(SVG + 'circle')).findtext(SVG + 'title').startswith('alpha：每次运行平均 1,200 tokens，成功率 ')
        _records = RECORDS + rows('gamma', {'t1': [True]}, usd=None) + \
            [dict(_r, config='delta', usd=None, tokens_in=10) for _r in rows('delta', {'t1': [True]})]
        _note = next(_x for _x in texts(figures.cost(tables.main(_records), tables.cost(_records))) if '未画出' in _x)
        assert _note == ('纵轴：成功率，须线为 95% 区间。左上方又便宜又好；只有 token 数、没有美元花费，未画出：delta'
                         '；没有花费数据，未画出：gamma')

    def test_a_cost_point_without_an_interval_has_no_whisker(self):
        _main = [{'config': 'x', 'success_rate': 0.5, 'low': 0.2, 'high': None}]
        _root = well_formed(figures.cost(_main, [{'config': 'x', 'usd': 0.1}]))
        assert not by_class(_root, 'path', 'whisker') and len(list(_root.iter(SVG + 'circle'))) == 1
