#!/usr/bin/env python3
"""
Sight MCP Server -- fast, lightweight screen capture for agent visual feedback.

Gives an agent two speeds of vision, modeled loosely on how human vision
splits between quick verification and deliberate reading:

  - glance: ultra-fast, low-res capture for action verification
            ("did my click land?")
  - look:   higher-quality capture for reading text and seeing detail

Multi-monitor support:
  - monitor=0: all monitors combined (full desktop)
  - monitor=1: primary monitor (default)
  - monitor=2: secondary monitor, etc.

Designed to complement a full accessibility-tree snapshot tool, not replace
it: snapshots are for strategic planning over UI structure; sight is pure
visual feedback for fluid action sequences, at a fraction of the cost.

Dependencies: mcp, mss, Pillow  (see requirements.txt)

Run (stdio, e.g. from an MCP client config):
    python servers/sight_server.py
"""

import base64
import json
import os
from io import BytesIO

import mss  # type: ignore
from PIL import Image  # type: ignore

import mcp.server.stdio  # type: ignore
import mcp.types as types  # type: ignore
from mcp.server import NotificationOptions, Server  # type: ignore
from mcp.server.models import InitializationOptions  # type: ignore

# The server's advertised name; override with SIGHT_SERVER_NAME if you run
# several instances or want it namespaced for a specific agent.
SERVER_NAME = os.environ.get("SIGHT_SERVER_NAME", "sight")

server = Server(SERVER_NAME)

# Capture settings for the two speeds of vision
GLANCE_CONFIG = {
    "max_width": 960,
    "quality": 55,
    "description": "Fast low-res capture for action verification",
}

LOOK_CONFIG = {
    "max_width": 1440,
    "quality": 75,
    "description": "Higher quality capture for reading content",
}


def capture_screen(max_width: int, quality: int, monitor_index: int = 1) -> tuple[str, int, int, int, int]:
    """
    Capture a screen, resize, compress, and return as base64 JPEG.

    Args:
        max_width: Maximum width to resize to
        quality: JPEG compression quality (1-100)
        monitor_index: 0=all monitors, 1=primary, 2=secondary, etc.

    Returns: (base64_data, width, height, byte_size, monitor_count)
    """
    with mss.mss() as sct:
        monitor_count = len(sct.monitors) - 1  # subtract the "all" virtual monitor

        # Clamp monitor index to valid range; fall back to primary
        if monitor_index < 0 or monitor_index > monitor_count:
            monitor_index = 1

        monitor = sct.monitors[monitor_index]
        screenshot = sct.grab(monitor)

        img = Image.frombytes("RGB", screenshot.size, screenshot.bgra, "raw", "BGRX")

        if img.width > max_width:
            ratio = max_width / img.width
            new_height = int(img.height * ratio)
            img = img.resize((max_width, new_height), Image.LANCZOS)

        buffer = BytesIO()
        img.save(buffer, format="JPEG", quality=quality, optimize=True)

        jpeg_bytes = buffer.getvalue()
        b64_data = base64.standard_b64encode(jpeg_bytes).decode("utf-8")

        return b64_data, img.width, img.height, len(jpeg_bytes), monitor_count


MONITOR_SCHEMA = {
    "monitor": {
        "type": "integer",
        "description": "Which monitor to capture. 0=all monitors combined, 1=primary (default), 2=secondary, etc.",
        "default": 1,
    }
}


@server.list_tools()
async def handle_list_tools() -> list[types.Tool]:
    """List available tools."""
    return [
        types.Tool(
            name="glance",
            description=(
                "Ultra-fast screen capture for action verification. "
                "Low resolution, small size. Use after clicks/typing to quickly "
                "check if the action worked. Returns only an image, no DOM analysis."
            ),
            inputSchema={
                "type": "object",
                "properties": MONITOR_SCHEMA,
            },
        ),
        types.Tool(
            name="look",
            description=(
                "Higher quality screen capture for reading text and seeing detail. "
                "Use when you need to read content on screen, see fine details, "
                "or examine a page more carefully. Still faster than a full snapshot."
            ),
            inputSchema={
                "type": "object",
                "properties": MONITOR_SCHEMA,
            },
        ),
    ]


@server.call_tool()
async def handle_call_tool(
    name: str, arguments: dict | None
) -> list[types.TextContent | types.ImageContent]:
    """Handle tool calls."""

    if name == "glance":
        config = GLANCE_CONFIG
    elif name == "look":
        config = LOOK_CONFIG
    else:
        return [types.TextContent(
            type="text",
            text=json.dumps({"error": f"Unknown tool: {name}"})
        )]

    monitor_index = 1
    if arguments:
        monitor_index = arguments.get("monitor", 1)

    try:
        b64_data, width, height, byte_size, monitor_count = capture_screen(
            max_width=config["max_width"],
            quality=config["quality"],
            monitor_index=monitor_index,
        )

        info = types.TextContent(
            type="text",
            text=json.dumps({
                "mode": name,
                "monitor": monitor_index,
                "monitors_available": monitor_count,
                "resolution": f"{width}x{height}",
                "size_kb": round(byte_size / 1024, 1),
            })
        )

        image = types.ImageContent(
            type="image",
            data=b64_data,
            mimeType="image/jpeg",
        )

        return [info, image]

    except Exception as e:
        return [types.TextContent(
            type="text",
            text=json.dumps({"error": f"Screen capture failed: {e}"})
        )]


async def main():
    """Run the MCP server over stdio."""
    async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            InitializationOptions(
                server_name=SERVER_NAME,
                server_version="1.1.0",
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
