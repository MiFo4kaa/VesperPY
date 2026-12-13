import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, time, timezone
from pathlib import Path

import aiomysql
import disnake
from disnake.ext import commands, tasks
import aiohttp
import yaml


# ==========================================
# КОНФИГУРАЦИЯ
# ==========================================
def loadMainConfig() -> dict:
    configPath = Path("config.yaml")
    if not configPath.exists():
        raise FileNotFoundError("Файл config.yaml не найден.")
    with open(configPath, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


mainConfig = loadMainConfig()
cogConfig = mainConfig.get("uwatch", {})


class Config:
    GUILD_ID = mainConfig.get("guild_id")
    LOG_CHANNEL_ID = cogConfig.get("log_channel_id")

    # HTTP API VesperBridge
    apiConfig = mainConfig.get("api", {})
    API_HOST = apiConfig.get("host", "127.0.0.1")
    API_PORT = int(apiConfig.get("port", 8080))
    API_TOKEN = apiConfig.get("token", "")
    API_BASE_URL = f"http://{API_HOST}:{API_PORT}"

    # MySQL Конфигурация
    mysqlConfig = mainConfig.get("mysql", {})
    DB_HOST = mysqlConfig.get("host", "127.0.0.1")
    DB_PORT = int(mysqlConfig.get("port", 3306))
    DB_USER = mysqlConfig.get("user", "root")
    DB_PASSWORD = str(mysqlConfig.get("password", ""))
    DB_NAME = mysqlConfig.get("database", "vespera_db")


# ==========================================
# МЕНЕДЖЕР БАЗЫ ДАННЫХ (MySQL)
# ==========================================
class Database:
    pool: aiomysql.Pool | None = None
    _bot: commands.Bot | None = None

    @classmethod
    def bind(cls, bot: commands.Bot, owner_id: int) -> None:
        cls._bot = bot
        registered: set[int] | None = getattr(bot, "_shared_mysql_owners", None)
        if registered is None:
            registered = set()
            setattr(bot, "_shared_mysql_owners", registered)
        registered.add(owner_id)

    @classmethod
    def unbind(cls, owner_id: int) -> None:
        if cls._bot is not None:
            registered: set[int] | None = getattr(cls._bot, "_shared_mysql_owners", None)
            if registered is not None:
                registered.discard(owner_id)

    @staticmethod
    def _is_pool_closed(pool: aiomysql.Pool | None) -> bool:
        if pool is None:
            return True
        return bool(getattr(pool, "closed", False) or getattr(pool, "_closed", False))

    @classmethod
    def _get_holder(cls):
        return cls._bot if cls._bot is not None else cls

    @classmethod
    def _get_lock(cls) -> asyncio.Lock:
        holder = cls._get_holder()
        lock: asyncio.Lock | None = getattr(holder, "_shared_mysql_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            setattr(holder, "_shared_mysql_lock", lock)
        return lock

    @classmethod
    async def init(cls) -> aiomysql.Pool:
        holder = cls._get_holder()
        pool: aiomysql.Pool | None = getattr(holder, "_shared_mysql_pool", None)
        if not cls._is_pool_closed(pool):
            cls.pool = pool
            return pool

        async with cls._get_lock():
            pool = getattr(holder, "_shared_mysql_pool", None)
            if cls._is_pool_closed(pool):
                pool = await aiomysql.create_pool(
                    host=Config.DB_HOST,
                    port=Config.DB_PORT,
                    user=Config.DB_USER,
                    password=Config.DB_PASSWORD,
                    db=Config.DB_NAME,
                    autocommit=True,
                    cursorclass=aiomysql.DictCursor,
                    minsize=0,
                    maxsize=5,
                    pool_recycle=280,
                    connect_timeout=10
                )
                setattr(holder, "_shared_mysql_pool", pool)
            cls.pool = pool
            return pool

    @classmethod
    @asynccontextmanager
    async def acquire(cls):
        pool = await cls.init()
        async with pool.acquire() as conn:
            await conn.ping(reconnect=True)
            yield conn

    @classmethod
    async def close(cls, force: bool = False) -> None:
        holder = cls._get_holder()
        if cls._bot is not None and not force:
            registered: set[int] | None = getattr(cls._bot, "_shared_mysql_owners", None)
            if registered:
                cls.pool = None
                return

        async with cls._get_lock():
            if cls._bot is not None and not force:
                registered = getattr(cls._bot, "_shared_mysql_owners", None)
                if registered:
                    cls.pool = None
                    return

            pool: aiomysql.Pool | None = getattr(holder, "_shared_mysql_pool", None)
            setattr(holder, "_shared_mysql_pool", None)
            cls.pool = None
            if pool is not None and not cls._is_pool_closed(pool):
                pool.close()
                await pool.wait_closed()

    @classmethod
    async def get_all_applicants(cls) -> list[dict]:
        """Получает всех пользователей из таблицы whitelist_applicants."""
        async with cls.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT user_id, nick FROM whitelist_applicants")
                return await cur.fetchall()

    @classmethod
    async def remove_applicant(cls, user_id: int) -> int:
        """Удаляет пользователя по user_id из таблицы whitelist_applicants."""
        async with cls.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute("DELETE FROM whitelist_applicants WHERE user_id = %s", (user_id,))
                return cur.rowcount


# ==========================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ (API & UI)
# ==========================================
async def api_whitelist_remove(minecraft_nick: str) -> str:
    """Отправляет POST-запрос к VesperBridge API на удаление никнейма из вайтлиста."""
    url = f"{Config.API_BASE_URL}/api/whitelist/remove"
    headers = {
        "Authorization": f"Bearer {Config.API_TOKEN}",
        "Content-Type": "application/json"
    }
    payload = {"username": minecraft_nick}

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=5.0)) as response:
                if response.status == 200:
                    data = await response.json()
                    return f"API Success: status={data.get('status')}"
                error_text = await response.text()
                return f"API Error {response.status}: {error_text}"
    except Exception as err:
        return f"API Connection Error: {err}"


def buildAutoPurgeEmbed(discordUserId: int, minecraftNick: str, apiStatus: str | None = None) -> disnake.Embed:
    embed = disnake.Embed(
        title="Автоматическая очистка вайтлиста",
        description=(
            f"Пользователь покинул Discord-сервер и был автоматически исключен.\n\n"
            f"**Discord ID:** `{discordUserId}`\n"
            f"**Minecraft Ник:** `{minecraftNick}`"
        ),
        color=0xE06C75,
        timestamp=datetime.now(timezone.utc)
    )
    if apiStatus:
        embed.add_field(name="API Ответ", value=f"```{apiStatus}```", inline=False)
    embed.set_footer(text="Uwatch")
    return embed


# ==========================================
# COG
# ==========================================
class UserWatchdog(commands.Cog):
    def __init__(self, botInstance: commands.Bot) -> None:
        self.botInstance = botInstance
        Database.bind(botInstance, id(self))

    async def cog_load(self) -> None:
        try:
            await Database.init()
        except Exception as err:
            print(f"[Uwatch] Не удалось инициализировать пул БД при загрузке (повтор при запросе): {err}")
        if not self.dailyAuditTask.is_running():
            self.dailyAuditTask.start()

    def cog_unload(self) -> None:
        self.dailyAuditTask.cancel()
        Database.unbind(id(self))
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(Database.close())
        except RuntimeError:
            pass

    # Запуск ровно в полночь по МСК (21:00 UTC)
    @tasks.loop(time=time(hour=21, minute=0, second=0, tzinfo=timezone.utc))
    async def dailyAuditTask(self) -> None:
        await self.botInstance.wait_until_ready()
        targetChannel = self.botInstance.get_channel(Config.LOG_CHANNEL_ID)
        if not targetChannel:
            return

        await self.performWhitelistAudit(targetChannel)

    async def performWhitelistAudit(self, feedbackChannel: disnake.TextChannel | None = None) -> int:
        targetGuild = self.botInstance.get_guild(Config.GUILD_ID)
        if not targetGuild:
            return 0

        applicants = await Database.get_all_applicants()
        if not applicants:
            return 0

        purgedCount = 0

        for record in applicants:
            discordUserId = record.get("user_id")
            minecraftNick = record.get("nick")

            if not discordUserId or not minecraftNick:
                continue

            try:
                # Проверяем наличие участника на сервере Discord
                await targetGuild.fetch_member(discordUserId)
            except disnake.NotFound:
                # Пользователь покинул сервер — удаляем запись из БД
                await Database.remove_applicant(discordUserId)

                # Отправляем POST-запрос на /api/whitelist/remove к плагину
                apiResult = await api_whitelist_remove(minecraftNick)

                purgedCount += 1

                if feedbackChannel:
                    logEmbed = buildAutoPurgeEmbed(discordUserId, minecraftNick, apiResult)
                    await feedbackChannel.send(embed=logEmbed)

                # Небольшая пауза между запросами для снижения нагрузки на Discord API и HTTP-сервер плагина
                await asyncio.sleep(0.5)
            except disnake.HTTPException:
                continue

        return purgedCount

    @commands.slash_command(
        name="checkusers",
        description="Проверить вайтлист и автоматически удалить покинувших сервер игроков"
    )
    async def manualAuditCommand(self, interaction: disnake.ApplicationCommandInteraction) -> None:
        if not interaction.author.guild_permissions.administrator:
            await interaction.response.send_message(
                "У вас нет прав администратора для выполнения этой команды.",
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        targetChannel = self.botInstance.get_channel(Config.LOG_CHANNEL_ID) or interaction.channel
        purgedTotal = await self.performWhitelistAudit(feedbackChannel=targetChannel)

        if purgedTotal > 0:
            await interaction.followup.send(
                f"Проверка завершена. Автоматически удалено пользователей: **{purgedTotal}**.",
                ephemeral=True
            )
        else:
            await interaction.followup.send(
                "Все игроки из вайтлиста присутствуют на сервере.",
                ephemeral=True
            )


def setup(botInstance: commands.Bot) -> None:
    botInstance.add_cog(UserWatchdog(botInstance))
    print("cog: Uwatch.py загружен")