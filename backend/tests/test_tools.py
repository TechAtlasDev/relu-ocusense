import pytest
from unittest.mock import patch, MagicMock
from app.tools.calculator import calculate_expression
from app.tools.browser import search_web, read_webpage
from app.tools import get_all_tools


def test_calculate_expression_tool():
    res = calculate_expression.invoke({"expression": "25 * 4"})
    assert "100" in res


def test_calculate_expression_error():
    res = calculate_expression.invoke({"expression": "invalid +++ 1"})
    assert "Error" in res or "No se pudo" in res


def test_get_all_tools_registration():
    tools = get_all_tools()
    assert len(tools) == 3
    names = [t.name for t in tools]
    assert "calculate_expression" in names
    assert "search_web" in names
    assert "read_webpage" in names


@patch("app.tools.browser.DDGS")
def test_search_web_tool_success(mock_ddgs_cls):
    mock_instance = MagicMock()
    mock_instance.text.return_value = [
        {
            "title": "Python Programming",
            "href": "https://www.python.org",
            "body": "Official Python website and documentation.",
        }
    ]
    mock_ddgs_cls.return_value.__enter__.return_value = mock_instance

    res = search_web.invoke({"query": "python tutorial"})
    assert "Python Programming" in res
    assert "https://www.python.org" in res


@patch("app.tools.browser.DDGS")
def test_search_web_tool_no_results(mock_ddgs_cls):
    mock_instance = MagicMock()
    mock_instance.text.return_value = []
    mock_ddgs_cls.return_value.__enter__.return_value = mock_instance

    res = search_web.invoke({"query": "nonexistent_query_12345"})
    assert "No se encontraron resultados" in res


@patch("app.tools.browser.httpx.Client")
def test_read_webpage_tool_success(mock_client_cls):
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = "<html><body><p>Hello world from website</p><script>bad()</script></body></html>"
    mock_response.raise_for_status = MagicMock()
    mock_client.get.return_value = mock_response
    mock_client_cls.return_value.__enter__.return_value = mock_client

    res = read_webpage.invoke({"url": "https://example.com"})
    assert "Hello world from website" in res
    assert "bad()" not in res


@patch("app.tools.browser.httpx.Client")
def test_read_webpage_tool_error(mock_client_cls):
    mock_client = MagicMock()
    mock_client.get.side_effect = Exception("Connection timeout")
    mock_client_cls.return_value.__enter__.return_value = mock_client

    res = read_webpage.invoke({"url": "https://invalid-url.fake"})
    assert "Error al acceder" in res
