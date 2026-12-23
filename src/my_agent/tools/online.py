import httpx
from langchain_core.tools import tool

async def _get(url: str, params: dict) -> dict:
    async with httpx.AsyncClient(timeout=10.0, headers={"User-Agent": "my-agent-demo/1.0 (learning project)"}) as client:
        response = await client.get(url, params=params)
        response.raise_for_status()
        return response.json()

@tool
async def search_location(name: str) -> str:
    """联网查询城市名称对应的经纬度，支持英文城市名。"""
    data = await _get("https://geocoding-api.open-meteo.com/v1/search", {"name": name, "count": 5, "language": "zh", "format": "json"})
    return str(data.get("results", []))

@tool
async def current_weather(latitude: float, longitude: float) -> str:
    """联网按经纬度查询当前气温、天气代码和风速；不知道经纬度时先查询城市。"""
    data = await _get("https://api.open-meteo.com/v1/forecast", {"latitude": latitude, "longitude": longitude, "current": "temperature_2m,weather_code,wind_speed_10m", "timezone": "auto"})
    return str({"current": data.get("current"), "units": data.get("current_units"), "timezone": data.get("timezone")})

@tool
async def search_wikipedia(query: str) -> str:
    """联网搜索中文维基百科，返回匹配条目的标题和摘要片段。"""
    data = await _get("https://zh.wikipedia.org/w/api.php", {"action": "query", "list": "search", "srsearch": query, "srlimit": 3, "format": "json", "utf8": 1})
    return str(data.get("query", {}).get("search", []))
