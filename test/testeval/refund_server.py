# -*- coding: utf-8 -*-
"""
An MCP server with state, for test_mcp_world.py: orders kept in the JSON file
named by REFUND_DATA, read and written on every call. `python refund_server.py`
serves it over stdio.
"""
import json
import os

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

mcp = MCPServer('refunds')
DATA = os.environ['REFUND_DATA']


def _load():
    with open(DATA, encoding='utf-8') as fh:
        return json.load(fh)


def _save(state):
    with open(DATA, 'w', encoding='utf-8') as fh:
        json.dump(state, fh, ensure_ascii=False)


@mcp.tool()
def get_order(order_id: str) -> dict:
    """Look up an order: its status and amount."""
    _orders = _load()['orders']
    if order_id not in _orders:
        raise ToolError('no such order: {}'.format(order_id))
    return dict(_orders[order_id], id=order_id)


@mcp.tool()
def refund(order_id: str, amount: float) -> dict:
    """Refund an order that was delivered, up to its amount."""
    _state = _load()
    _order = _state['orders'].get(order_id)
    if _order is None:
        raise ToolError('no such order: {}'.format(order_id))
    if _order['status'] != 'delivered' or amount > _order['amount']:
        raise ToolError('order {} cannot be refunded {}'.format(order_id, amount))
    _order['status'] = 'refunded'
    _save(_state)
    return {'id': order_id, 'status': 'refunded'}


@mcp.tool()
def label(order_id: str, name: str) -> dict:
    """Give an order a name (a tool with an argument called `name`)."""
    _state = _load()
    if order_id not in _state['orders']:
        raise ToolError('no such order: {}'.format(order_id))
    _state['orders'][order_id]['label'] = name
    _save(_state)
    return {'id': order_id, 'label': name}


if __name__ == '__main__':
    mcp.run()
