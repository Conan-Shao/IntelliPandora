# -*- coding: utf-8 -*-
"""An MCP server whose tool takes a model parameter -- written with $defs and $ref -- in two versions (V=2 adds an optional field to the model): CR41."""
import os
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel

mcp = MCPServer('orders')

if os.environ.get('V') == '2':
    class Address(BaseModel):
        city: str
        zip: str = ''                 # an optional field added
else:
    class Address(BaseModel):
        city: str


@mcp.tool()
def ship(order_id: str, to: Address) -> str:
    """Ship an order."""
    return 'ok'


if __name__ == '__main__':
    mcp.run()
