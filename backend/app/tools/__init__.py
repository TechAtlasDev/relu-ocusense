from langchain_core.tools import BaseTool
from .calculator import calculate_expression
from .browser import search_web, read_webpage


def get_all_tools() -> list[BaseTool]:
    """Retorna la lista centralizada de herramientas disponibles para CuVo."""
    return [
        calculate_expression,
        search_web,
        read_webpage,
    ]
