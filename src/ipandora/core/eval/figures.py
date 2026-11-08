# -*- coding: utf-8 -*-
"""
@Author: Shao Feng
@File  : figures.py
@Time  : 2026-11-08

The figures of an evaluation report, from the raw results alone -- the same
records, and the same numbers, as `ipandora eval table` (tables.py): a
figure is the table drawn, never a number typed in.

    ipandora eval figures results/*.jsonl -o results/figures/

Three SVG files, plain and self-contained (no script, no font, nothing
fetched), readable in a browser, on GitHub and in a PDF:

- success.svg: each configuration's success rate (each task's rate, averaged
  over tasks) as a bar, its 95% interval as a whisker, the numbers printed;
- cost.svg: the mean cost of a run (money; tokens when no run reported
  money) against the success rate, one labelled point per configuration,
  the interval as a vertical whisker -- cheaper and better is up and left;
- failures.svg: why the runs of each configuration failed, one panel per
  configuration over the same reasons, each bar the share of that
  configuration's failed runs, the count printed.

One hue throughout: a configuration is named by its label, a reason by its
row, never by a colour alone. Every mark carries a <title> (the hover text in
a browser), and the table of `eval table` is the table view. Colours follow
the light / dark steps of the report (prefers-color-scheme).
"""
import html
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ipandora.core.eval import tables, testgen

STYLE = '''<style>
  .surface { fill: #fcfcfb; }
  .mark { fill: #2a78d6; }
  .whisker { stroke: #52514e; stroke-width: 2; fill: none; }
  .grid { stroke: #e4e3df; stroke-width: 1; }
  .axis { stroke: #b8b7b0; stroke-width: 1; fill: none; }
  text { font-family: system-ui, -apple-system, "Segoe UI", "PingFang SC", "Noto Sans CJK SC", sans-serif;
         fill: #0b0b0b; font-size: 13px; }
  .muted { fill: #52514e; font-size: 12px; }
  .title { font-size: 15px; font-weight: 600; }
  .point { fill: #2a78d6; stroke: #fcfcfb; stroke-width: 2; }
  .halo { stroke: #fcfcfb; stroke-width: 4; paint-order: stroke; stroke-linejoin: round; }
  @media (prefers-color-scheme: dark) {
    .surface { fill: #1a1a19; }
    .mark, .point { fill: #3987e5; }
    .point, .halo { stroke: #1a1a19; }
    .whisker { stroke: #c3c2b7; }
    .grid { stroke: #33332f; }
    .axis { stroke: #5c5b55; }
    text { fill: #f0efec; }
    .muted { fill: #c3c2b7; }
  }
</style>'''

LEFT = 16
"""Gutter, px."""


def _e(text: Any) -> str:
    return html.escape(str(text), quote=True)


def _pct(value: Optional[float], digits: int = 0) -> str:
    return '—' if value is None else '{:.{d}f}%'.format(100 * value, d=digits)


def _label_width(labels: Sequence[str]) -> int:
    """Room for the longest label: CJK characters are about twice as wide as Latin ones."""
    _longest = max([sum(13 if ord(_ch) > 0x2E80 else 7.5 for _ch in str(_l)) for _l in labels] or [0])
    return int(min(max(_longest + 12, 80), 260))


def _svg(width: int, height: int, title: str, description: str, body: List[str]) -> str:
    return '\n'.join([
        '<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" '
        'aria-labelledby="t d">'.format(w=width, h=height),
        '<title id="t">{}</title>'.format(_e(title)),
        '<desc id="d">{}</desc>'.format(_e(description)),
        STYLE,
        '<rect class="surface" x="0" y="0" width="{}" height="{}"/>'.format(width, height),
        '<text class="title" x="{}" y="24">{}</text>'.format(LEFT, _e(title)),
    ] + body + ['</svg>', ''])


def _bar(x: float, y: float, w: float, h: float, tip: str) -> str:
    """A bar anchored at x, with its 4 px rounded end at the data end (right)."""
    if w <= 0:
        return ''
    _r = min(4.0, w / 2, h / 2)
    _path = ('M{x0:.1f},{y0:.1f} H{x1:.1f} Q{x2:.1f},{y0:.1f} {x2:.1f},{y1:.1f} V{y2:.1f} '
             'Q{x2:.1f},{y3:.1f} {x1:.1f},{y3:.1f} H{x0:.1f} Z').format(
        x0=x, x1=x + w - _r, x2=x + w, y0=y, y1=y + _r, y2=y + h - _r, y3=y + h)
    return '<path class="mark" d="{}"><title>{}</title></path>'.format(_path, _e(tip))


def _ticks(x0: float, width: float, y_top: float, y_bottom: float, steps=(0, .25, .5, .75, 1.0)) -> List[str]:
    _out = []
    for _s in steps:
        _x = x0 + _s * width
        _out.append('<line class="grid" x1="{x:.1f}" y1="{a:.1f}" x2="{x:.1f}" y2="{b:.1f}"/>'.format(
            x=_x, a=y_top, b=y_bottom))
        _out.append('<text class="muted" x="{:.1f}" y="{:.1f}" text-anchor="middle">{}</text>'.format(
            _x, y_bottom + 16, _pct(_s)))
    return _out


def success(main: List[Dict[str, Any]], plot_width: int = 360) -> str:
    """Each configuration's success rate and 95% interval (tables.main)."""
    _rows = [_r for _r in main if _r.get('success_rate') is not None]
    _names = [_r['config'] for _r in _rows]
    _lw = _label_width(_names)
    _x0 = LEFT + _lw
    _band, _bar_h, _top = 40, 18, 48
    _bottom = _top + _band * max(len(_rows), 1)
    _width = _x0 + plot_width + 150
    _body = _ticks(_x0, plot_width, _top - 6, _bottom)
    for _i, _r in enumerate(_rows):
        _y = _top + _i * _band + (_band - _bar_h) / 2
        _mid = _y + _bar_h / 2
        _rate, _lo, _hi = _r['success_rate'], _r.get('low'), _r.get('high')
        _tip = '{}：成功率 {}，95% 区间 {} – {}，{} 道题，{} 次有结论的运行'.format(
            _r['config'], _pct(_rate, 1), _pct(_lo, 1), _pct(_hi, 1), _r.get('tasks'), _r.get('decided'))
        _body.append('<text x="{}" y="{:.1f}" dominant-baseline="middle">{}</text>'.format(
            LEFT, _mid, _e(_r['config'])))
        _body.append(_bar(_x0, _y, _rate * plot_width, _bar_h, _tip))
        _end = _x0 + _rate * plot_width
        if _lo is not None and _hi is not None:
            _a, _b = _x0 + _lo * plot_width, _x0 + _hi * plot_width
            _body.append('<path class="whisker" d="M{a:.1f},{t:.1f} V{u:.1f} M{a:.1f},{m:.1f} H{b:.1f} '
                         'M{b:.1f},{t:.1f} V{u:.1f}"><title>{tip}</title></path>'.format(
                             a=_a, b=_b, m=_mid, t=_mid - 6, u=_mid + 6, tip=_e(_tip)))
            _end = max(_end, _b)
        _body.append('<text x="{:.1f}" y="{:.1f}" dominant-baseline="middle">{} <tspan class="muted">（{} – {}）'
                     '</tspan></text>'.format(_end + 8, _mid, _pct(_rate), _pct(_lo), _pct(_hi)))
    _body.append('<line class="axis" x1="{x}" y1="{a}" x2="{x}" y2="{b}"/>'.format(x=_x0, a=_top - 6, b=_bottom))
    _body.append('<text class="muted" x="{}" y="{}">每题成功率的平均；须线为 95% 区间（题目和各次运行一起重抽样）</text>'.format(
        LEFT, _bottom + 40))
    # a configuration whose every run ended without a verdict is named, not silently left out (CR24)
    _undecided = [_r['config'] for _r in main if _r.get('success_rate') is None]
    if _undecided:
        _body.append('<text class="muted" x="{}" y="{}">{}</text>'.format(
            LEFT, _bottom + 60, _e('没有一次有结论的运行，未画出：' + '、'.join(_undecided))))
    return _svg(_width, _bottom + (76 if _undecided else 56), '成功率', '每个配置的成功率和 95% 区间：' + '；'.join(
        '{} {}（{} – {}）'.format(_r['config'], _pct(_r['success_rate']), _pct(_r.get('low')), _pct(_r.get('high')))
        for _r in _rows), _body)


def _nice(top: float) -> Tuple[float, List[float]]:
    """An axis maximum at or above `top` and its ticks: 1, 2 or 5 times a power of ten, in 4–5 steps."""
    if top <= 0:
        return 1.0, [0.0, 0.25, 0.5, 0.75, 1.0]
    import math
    _raw = top / 4
    _power = 10 ** math.floor(math.log10(_raw))
    _step = next(_m * _power for _m in (1, 2, 2.5, 5, 10) if _m * _power >= _raw)
    _n = int(math.ceil(top / _step - 1e-9))
    return _step * _n, [_step * _i for _i in range(_n + 1)]


def _decimals(value: float, at_least: int = 0) -> int:
    """The fewest decimals, at least `at_least`, that write `value` exactly (to 1e-9; at most 6)."""
    for _d in range(at_least, 7):
        if abs(round(value, _d) - value) < 1e-9:
            return _d
    return 6


def _money(value: float, unit: str, step: Optional[float] = None) -> str:
    """
    A cost as printed. With `step` (an axis tick), as many decimals as the step
    needs, so every tick reads exactly its position -- 0.025 is "$0.025", not
    "$0.03" (CR24). Without, a value under a cent keeps two significant figures.
    """
    if unit == 'usd':
        if step is not None:
            _digits = _decimals(step, 2)
        elif value == 0 or value >= 0.01:
            _digits = 2
        else:
            import math
            _digits = min(6, 1 - int(math.floor(math.log10(value))))
        return '${:.{d}f}'.format(value, d=_digits)
    return '{:,.{d}f}'.format(value, d=_decimals(step) if step is not None else 0)


def _spread(positions: List[float], gap: float = 16.0, low: Optional[float] = None,
            high: Optional[float] = None) -> List[float]:
    """
    Label positions at least `gap` apart, each as near its own point as that
    allows, and none past `high`: labels pushed below the plot landed on the
    axis' tick labels -- two configurations at 0% are common (CR24). Then
    none above `low`, when there is room for them all.
    """
    _order = sorted(range(len(positions)), key=lambda _i: positions[_i])
    _out = list(positions)
    for _n, _i in enumerate(_order[1:], 1):
        _prev = _out[_order[_n - 1]]
        if _out[_i] - _prev < gap:
            _out[_i] = _prev + gap
    if high is not None and _order:
        _next = high
        for _i in reversed(_order):
            _out[_i] = min(_out[_i], _next)
            _next = _out[_i] - gap
    if low is not None and _order and _out[_order[0]] < low:
        _shift = low - _out[_order[0]]
        _out = [_y + _shift for _y in _out]
    return _out


def cost(main: List[Dict[str, Any]], costs: List[Dict[str, Any]], plot: int = 360) -> str:
    """Mean cost of a run against success rate, one point per configuration (tables.main, tables.cost)."""
    _cost = {_c['config']: _c for _c in costs}
    _unit = 'usd' if any(_c.get('usd') is not None for _c in costs) else 'tokens'

    def _x(config: str) -> Optional[float]:
        _c = _cost.get(config) or {}
        if _unit == 'usd':
            return _c.get('usd')
        _parts = [_c.get(_k) for _k in ('tokens_in', 'tokens_out')]
        return sum(_p for _p in _parts if _p is not None) if any(_p is not None for _p in _parts) else None
    _points = [(_r, _x(_r['config'])) for _r in main if _r.get('success_rate') is not None]
    _missing = [_r['config'] for _r, _v in _points if _v is None]
    # a configuration that reported tokens and no money is not one without cost data (CR24)
    _tokens_only = [_c for _c in _missing if any((_cost.get(_c) or {}).get(_k) is not None
                                                for _k in ('tokens_in', 'tokens_out'))]
    _missing = [_c for _c in _missing if _c not in _tokens_only]
    _points = [(_r, _v) for _r, _v in _points if _v is not None]
    _xmax, _xticks = _nice(max([_v for _, _v in _points] or [0]) * 1.1)
    _x0, _top = LEFT + 56, 48
    _bottom = _top + plot
    _width = _x0 + plot + 160
    _body = []
    for _s in (0, .25, .5, .75, 1.0):
        _y = _bottom - _s * plot
        _body.append('<line class="grid" x1="{a}" y1="{y:.1f}" x2="{b}" y2="{y:.1f}"/>'.format(a=_x0, b=_x0 + plot, y=_y))
        _body.append('<text class="muted" x="{}" y="{:.1f}" text-anchor="end" dominant-baseline="middle">{}</text>'.format(
            _x0 - 6, _y, _pct(_s)))
    for _t in _xticks:
        _x = _x0 + (_t / _xmax) * plot
        _body.append('<text class="muted" x="{:.1f}" y="{}" text-anchor="middle">{}</text>'.format(
            _x, _bottom + 16, _money(_t, _unit, _xticks[1] if len(_xticks) > 1 else None)))
    _body.append('<path class="axis" d="M{a},{t} V{b} H{r}"/>'.format(a=_x0, t=_top, b=_bottom, r=_x0 + plot))
    # labels never on top of each other: two configurations close in cost and rate are common
    _label_y = _spread([_bottom - _r['success_rate'] * plot for _r, _ in _points], low=_top, high=_bottom)
    for (_r, _v), _ly in zip(_points, _label_y):
        _x = _x0 + (_v / _xmax) * plot
        _y = _bottom - _r['success_rate'] * plot
        _tip = '{}：每次运行平均 {}，成功率 {}（{} – {}）'.format(
            _r['config'], _money(_v, _unit) + ('' if _unit == 'usd' else ' tokens'), _pct(_r['success_rate'], 1),
            _pct(_r.get('low'), 1), _pct(_r.get('high'), 1))
        if _r.get('low') is not None and _r.get('high') is not None:
            _a, _b = _bottom - _r['low'] * plot, _bottom - _r['high'] * plot
            _body.append('<path class="whisker" d="M{l:.1f},{a:.1f} H{rr:.1f} M{x:.1f},{a:.1f} V{b:.1f} '
                         'M{l:.1f},{b:.1f} H{rr:.1f}"><title>{tip}</title></path>'.format(
                             x=_x, a=_a, b=_b, l=_x - 5, rr=_x + 5, tip=_e(_tip)))
        _body.append('<circle class="point" cx="{:.1f}" cy="{:.1f}" r="6"><title>{}</title></circle>'.format(
            _x, _y, _e(_tip)))
        if abs(_ly - _y) > 1:
            _body.append('<line class="grid" x1="{:.1f}" y1="{:.1f}" x2="{:.1f}" y2="{:.1f}"/>'.format(
                _x + 7, _y, _x + 12, _ly))
        _body.append('<text class="halo" x="{:.1f}" y="{:.1f}" dominant-baseline="middle">{}</text>'.format(
            _x + 14, _ly, _e(_r['config'])))
    _axis = '每次运行的平均花费（美元）' if _unit == 'usd' else '每次运行的平均 token（输入 + 输出）'
    _body.append('<text class="muted" x="{:.1f}" y="{}" text-anchor="middle">{}</text>'.format(
        _x0 + plot / 2, _bottom + 36, _axis))
    _note = '纵轴：成功率，须线为 95% 区间。左上方又便宜又好'
    if _tokens_only:
        _note += '；只有 token 数、没有美元花费，未画出：' + '、'.join(_tokens_only)
    if _missing:
        _note += '；没有花费数据，未画出：' + '、'.join(_missing)
    _body.append('<text class="muted" x="{}" y="{}">{}</text>'.format(LEFT, _bottom + 58, _e(_note)))
    return _svg(_width, _bottom + 74, '花费与成功率', '每个配置一个点：' + '；'.join(
        '{} {} / {}'.format(_r['config'], _money(_v, _unit), _pct(_r['success_rate'])) for _r, _v in _points), _body)


def failures(reasons: List[Dict[str, Any]], panel: int = 200) -> str:
    """Why runs failed, one panel per configuration over the same reasons (tables.reasons)."""
    _shown = [_k for _k in testgen.REASONS if any(_r.get(_k) for _r in reasons)]
    _labels = [testgen.REASONS[_k] for _k in _shown]
    _lw = _label_width(_labels)
    _band, _bar_h, _top = 30, 16, 72
    _gap = 64
    _bottom = _top + _band * max(len(_shown), 1)
    _width = LEFT + _lw + len(reasons) * (panel + _gap)
    _body = []
    for _i, _label in enumerate(_labels):
        _body.append('<text x="{}" y="{:.1f}" dominant-baseline="middle">{}</text>'.format(
            LEFT, _top + _i * _band + _band / 2, _e(_label)))
    for _p, _r in enumerate(reasons):
        _x0 = LEFT + _lw + _p * (panel + _gap)
        _failed = _r['runs'] - _r.get('succeeded', 0)
        _body.append('<text x="{}" y="52">{} <tspan class="muted">失败 {} / {} 次</tspan></text>'.format(
            _x0, _e(_r['config']), _failed, _r['runs']))
        _body.append('<line class="axis" x1="{x}" y1="{a}" x2="{x}" y2="{b}"/>'.format(x=_x0, a=_top, b=_bottom))
        for _i, _k in enumerate(_shown):
            _n = int(_r.get(_k) or 0)
            _share = _n / _failed if _failed else 0.0
            _y = _top + _i * _band + (_band - _bar_h) / 2
            _tip = '{}：{} {} 次，占失败的 {}'.format(_r['config'], testgen.REASONS[_k], _n, _pct(_share, 1))
            _body.append(_bar(_x0, _y, _share * panel, _bar_h, _tip))
            _body.append('<text class="muted" x="{:.1f}" y="{:.1f}" dominant-baseline="middle">{}</text>'.format(
                _x0 + _share * panel + 6, _y + _bar_h / 2, '{}（{}）'.format(_n, _pct(_share)) if _n else '0'))
    if not _shown:
        _body.append('<text class="muted" x="{}" y="{}">没有失败的运行</text>'.format(LEFT, _top + 12))
    _body.append('<text class="muted" x="{}" y="{}">条长为该原因占这个配置失败运行的比例；数字是次数。原因的含义见 testgen.REASONS</text>'.format(
        LEFT, _bottom + 28))
    return _svg(max(_width, 420), _bottom + 44, '失败原因', '每个配置失败运行的原因分布：' + '；'.join(
        '{} {}'.format(_r['config'], '、'.join('{} {}'.format(testgen.REASONS[_k], _r.get(_k)) for _k in _shown
                                              if _r.get(_k))) for _r in reasons), _body)


NAMES = ('success', 'cost', 'failures')
"""Every figure `figures()` can make, by file name without .svg."""


def figures(rows: List[Dict[str, Any]], k: Optional[int] = None) -> Dict[str, str]:
    """name -> SVG text: success, cost, failures (failures only for test-generation runs)."""
    _t = tables.tables(rows, k=k)
    _out = {'success': success(_t['main']), 'cost': cost(_t['main'], _t['cost'])}
    if _t['reasons']:
        _out['failures'] = failures(_t['reasons'])
    return _out


__all__ = ['figures', 'success', 'cost', 'failures', 'NAMES']
