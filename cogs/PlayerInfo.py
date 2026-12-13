import asyncio
import datetime
import logging

import disnake
from disnake.ext import commands

from core.config import load_main_config
from core.database import Database

logger = logging.getLogger("vesper.player_info")

mainConfig = load_main_config()


class Config:
    MODERATOR_ROLE_ID = mainConfig.get("moderator_role_id")


class PlayerInfoRepository:
    @staticmethod
    async def get_player_info(nick: str) -> dict | None:
        async with Database.acquire() as conn:
            async with conn.cursor() as cur:
                query = """
                SELECT
                    player,
                    age,
                    join_reason,
                    source_info,
                    bio,
                    timestamp
                FROM player_info
                WHERE player = %s
                LIMIT 1
                """
                await cur.execute(query, (nick.strip(),))
                return await cur.fetchone()


def formatTimestamp(rawTimestamp: float | int | None) -> str:
    if not rawTimestamp:
        return "неизвестно"
    dateInstance = datetime.datetime.fromtimestamp(rawTimestamp)
    return dateInstance.strftime("%d/%m/%Y %H:%M")


def buildPlayerInfoContainer(applicationData: dict) -> disnake.ui.Container:
    player_nick = applicationData.get("player", "—")
    applicationDetails = (
        f"**Ваш никнейм в майнкрафте:**\n{player_nick}\n\n"
        f"**Сколько вам полных лет?**\n{applicationData.get('age') or '—'}\n\n"
        f"**Откуда вы узнали о нашем сервере?**\n{applicationData.get('source_info') or '—'}\n\n"
        f"**Чем вас заинтересовал наш сервер?**\n{applicationData.get('join_reason') or '—'}\n\n"
        f"**Расскажите о себе:**\n{applicationData.get('bio') or '—'}\n"
    )

    formattedSubmittedDate = formatTimestamp(applicationData.get("timestamp"))

    return disnake.ui.Container(
        disnake.ui.TextDisplay(content=f"## Заявка от {player_nick}\n"),
        disnake.ui.Separator(divider=True),
        disnake.ui.TextDisplay(content=applicationDetails),
        disnake.ui.Separator(divider=False),
        disnake.ui.TextDisplay(content=f"-# Дата подачи заявки: {formattedSubmittedDate}"),
        accent_colour=disnake.Colour(0x4F3D74),
    )


class PlayerInfoViewer(commands.Cog):
    def __init__(self, botInstance: commands.Bot) -> None:
        self.botInstance = botInstance
        Database.bind(botInstance, id(self))

    async def cog_load(self):
        try:
            await Database.init()
        except Exception as err:
            logger.warning("Не удалось инициализировать пул БД при загрузке: %s", err)

    def cog_unload(self):
        Database.unbind(id(self))
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(Database.close())
        except RuntimeError:
            pass

    @commands.slash_command(
        name="info",
        description="Информация об игроке (только для администрации)",
    )
    async def getPlayerInfo(
        self,
        interaction: disnake.ApplicationCommandInteraction,
        nick: str = commands.Param(description="Никнейм игрока для поиска в базе"),
    ) -> None:
        hasModeratorRole = any(role.id == Config.MODERATOR_ROLE_ID for role in interaction.author.roles)
        hasAdminAccess = interaction.author.guild_permissions.administrator

        if not (hasModeratorRole or hasAdminAccess):
            await interaction.response.send_message(
                "У вас нет необходимой роли для выполнения этой команды.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=False)

        playerRecord = await PlayerInfoRepository.get_player_info(nick)
        if not playerRecord:
            await interaction.followup.send(
                f"Ник `{nick}` не найден в базе данных.",
                ephemeral=True,
            )
            return

        infoContainer = buildPlayerInfoContainer(applicationData=playerRecord)
        await interaction.followup.send(components=[infoContainer])


def setup(botInstance: commands.Bot) -> None:
    botInstance.add_cog(PlayerInfoViewer(botInstance))
    logger.info("Модуль PlayerInfo загружен")
