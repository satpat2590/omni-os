#!/usr/bin/env python3
"""Read-only smoke check using the installed agent launcher and a private grant."""
import asyncio
import os
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    params = StdioServerParameters(command=str(Path(__file__).with_name("run_atma_mcp.sh").resolve()),
                                   env={"ATMA_CONNECTION_FILE": os.environ["ATMA_CONNECTION_FILE"]})
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        result = await session.call_tool("atma_whoami", {})
        if result.isError or not result.structuredContent:
            raise RuntimeError("Atma identity check failed")
        print("Connected with permissions:", ", ".join(result.structuredContent["permissions"]))


if __name__ == "__main__":
    asyncio.run(main())
