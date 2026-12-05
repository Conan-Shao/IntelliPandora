# -*- coding: utf-8 -*-
"""
An MCP server, built with the official SDK, whose surface depends on
CATALOG_VERSION: version 1 is the baseline, version 2 changes it in every way
docs/design/decisions/27 classifies (test_contract.py).

    python catalog_server.py              # stdio
"""
import os
from typing import Annotated, Literal, TypedDict

from mcp.server.mcpserver import MCPServer
from pydantic import Field

V2 = os.environ.get('CATALOG_VERSION') == '2'
mcp = MCPServer('catalog')


class Found(TypedDict):
    items: list
    total: int


class FoundV2(TypedDict):
    items: list

if not V2:
    @mcp.tool()
    def search(text: str, sort: Literal['price', 'name', 'newest'] = 'price') -> Found:
        """Search the catalog."""
        return {'items': [], 'total': 0}

    @mcp.tool()
    def stock(sku: Annotated[str, Field(pattern=r'^SKU-\d+$')]) -> int:
        """How many are in stock."""
        return 3

    @mcp.tool()
    def retire(sku: str) -> str:
        """Retire a product."""
        return 'ok'

    @mcp.prompt()
    def describe(sku: str) -> str:
        return 'Describe ' + sku
else:
    @mcp.tool()
    def search(text: str, region: str, sort: Literal['price', 'name'] = 'price', page: int = 1) -> FoundV2:
        """Search the whole catalog."""                         # description changed
        return {'items': []}                                    # `total` no longer returned

    @mcp.tool()
    def stock(sku: Annotated[str, Field(pattern=r'^[A-Z]+-\d+$')]) -> int:
        """How many are in stock."""                            # only the pattern changed
        return 3

    @mcp.tool()
    def price(sku: str) -> float:                               # added
        """The price."""
        return 1.0

    @mcp.prompt()
    def describe(sku: str, tone: str) -> str:                   # a required argument added
        return 'Describe ' + sku


if __name__ == '__main__':
    mcp.run()
