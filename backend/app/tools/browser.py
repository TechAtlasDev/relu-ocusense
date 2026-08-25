import httpx
from bs4 import BeautifulSoup
from duckduckgo_search import DDGS
from langchain_core.tools import tool


@tool
def search_web(query: str, max_results: int = 5) -> str:
    """Busca en internet utilizando DuckDuckGo. Devuelve los títulos, enlaces y resúmenes más relevantes para la consulta dada."""
    try:
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=max_results))
        
        if not results:
            return f"No se encontraron resultados web para: '{query}'."
        
        formatted = [f"Resultados de búsqueda para '{query}':\n"]
        for idx, item in enumerate(results, 1):
            title = item.get("title", "Sin título")
            link = item.get("href", "")
            body = item.get("body", "")
            formatted.append(f"{idx}. **{title}**\n   - URL: {link}\n   - Resumen: {body}")
        
        return "\n\n".join(formatted)
    except Exception as err:
        return f"Error al realizar la búsqueda web para '{query}': {err}"


@tool
def read_webpage(url: str, max_chars: int = 4000) -> str:
    """Descarga y extrae el texto legible de una página web a partir de su URL, eliminando scripts y estilos."""
    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            )
        }
        with httpx.Client(follow_redirects=True, timeout=12.0, headers=headers) as client:
            response = client.get(url)
            response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")

        # Remover etiquetas no informativas
        for tag in soup(["script", "style", "nav", "footer", "header", "noscript", "svg"]):
            tag.decompose()

        text = soup.get_text(separator=" ", strip=True)

        if not text:
            return f"No se pudo extraer contenido de texto relevante de la página {url}."

        truncated = text[:max_chars]
        suffix = "\n\n[... Contenido truncado por límite de longitud ...]" if len(text) > max_chars else ""
        return f"Contenido extraído de {url}:\n\n{truncated}{suffix}"

    except Exception as err:
        return f"Error al acceder o leer la página web '{url}': {err}"
