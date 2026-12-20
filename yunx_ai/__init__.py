"""yunx-ai：免付费的抖音/小红书解析（纯 HTTP），可作 CLI 或 MCP server。"""

__version__ = "0.4.0"


def resolve(url: str) -> dict:
    """按链接分派到对应平台解析器（7 个视频平台）。"""
    from . import media

    return media.resolve(url)