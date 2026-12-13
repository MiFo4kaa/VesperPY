import asyncio
import logging
import aiohttp

from core.config import load_main_config

logger = logging.getLogger("vesper.http")


class HttpClient:
    _session: aiohttp.ClientSession | None = None
    _lock: asyncio.Lock | None = None

    @classmethod
    def _get_lock(cls) -> asyncio.Lock:
        if cls._lock is None:
            cls._lock = asyncio.Lock()
        return cls._lock

    @classmethod
    async def get_session(cls) -> aiohttp.ClientSession:
        if cls._session is not None and not cls._session.closed:
            return cls._session
        async with cls._get_lock():
            if cls._session is None or cls._session.closed:
                cls._session = aiohttp.ClientSession()
            return cls._session

    @classmethod
    async def close(cls) -> None:
        if cls._session is not None and not cls._session.closed:
            await cls._session.close()
        cls._session = None


def _get_api_settings() -> tuple[str, dict[str, str]]:
    api_cfg = load_main_config().get("api", {})
    host = api_cfg.get("host", "127.0.0.1")
    port = int(api_cfg.get("port", 8080))
    token = api_cfg.get("token", "")
    base_url = f"http://{host}:{port}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    return base_url, headers


async def api_whitelist_add(minecraft_nick: str) -> bool:
    base_url, headers = _get_api_settings()
    url = f"{base_url}/api/whitelist/add"
    try:
        session = await HttpClient.get_session()
        async with session.post(
            url,
            json={"username": minecraft_nick},
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=5.0),
        ) as response:
            if response.status == 200:
                data = await response.json()
                logger.info("Whitelist add %s: %s", minecraft_nick, data.get("status"))
                return True
            error_text = await response.text()
            logger.error("API whitelist add error %s: %s", response.status, error_text)
            return False
    except Exception as err:
        logger.error("API connection error on whitelist add: %s", err)
        return False


async def api_whitelist_remove(minecraft_nick: str) -> str:
    base_url, headers = _get_api_settings()
    url = f"{base_url}/api/whitelist/remove"
    try:
        session = await HttpClient.get_session()
        async with session.post(
            url,
            json={"username": minecraft_nick},
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=5.0),
        ) as response:
            if response.status == 200:
                data = await response.json()
                return f"API Success: status={data.get('status')}"
            error_text = await response.text()
            return f"API Error {response.status}: {error_text}"
    except Exception as err:
        return f"API Connection Error: {err}"


async def api_fetch_bloom_nicks() -> list[str] | None:
    base_url, headers = _get_api_settings()
    url = f"{base_url}/api/groups/bloom"
    try:
        session = await HttpClient.get_session()
        async with session.get(
            url,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=10.0),
        ) as response:
            if response.status == 200:
                data = await response.json()
                return data.get("players", [])
            return None
    except Exception as err:
        logger.error("API connection error on bloom sync: %s", err)
        return None
