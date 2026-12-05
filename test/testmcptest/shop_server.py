# -*- coding: utf-8 -*-
"""An MCP server to test against, built with the official SDK: `python shop_server.py` serves it over stdio."""
import os
import sys
import time

from mcp.server.mcpserver import MCPServer

mcp = MCPServer('shop')


@mcp.tool()
def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b


@mcp.tool()
def order(order_id: str, verbose: bool = False) -> dict:
    """Look up an order."""
    if order_id == 'missing':
        raise ValueError('no such order: missing')
    return {'id': order_id, 'status': 'PAID', 'total': 100, 'lines': [{'sku': 'A', 'qty': 2}]}


@mcp.tool()
def echo(text: str) -> str:
    """Say it back, with what the server was started with."""
    return '{} (region={})'.format(text, os.environ.get('SHOP_REGION', 'unset'))


@mcp.tool()
def slow(seconds: float) -> str:
    """Take a while."""
    time.sleep(seconds)
    return 'done'


@mcp.tool()
def crash() -> str:
    """Stop the server, the hard way."""
    print('fatal: out of cheese', file=sys.stderr, flush=True)
    os._exit(3)


@mcp.resource('shop://orders/{order_id}')
def order_resource(order_id: str) -> str:
    return '{"id": "%s"}' % order_id


@mcp.prompt()
def greet(name: str) -> str:
    return 'Say hello to ' + name


if __name__ == '__main__':
    if sys.argv[1:2] == ['--http']:                 # python shop_server.py --http PORT: Streamable HTTP on 127.0.0.1
        mcp.run(transport='streamable-http', host='127.0.0.1', port=int(sys.argv[2]))
    else:
        mcp.run()
