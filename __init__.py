from .tools import register_tools

__all__ = ["register"]


def register(ctx) -> None:
    register_tools(ctx)
