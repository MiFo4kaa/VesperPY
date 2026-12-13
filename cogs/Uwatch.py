import asyncio
from datetime import datetime, time, timezone
import logging

import disnake
from disnake.ext import commands, tasks

from core.config import load_main_config
from core.database import Database
from core.http import api_whitelist_remove

logger = logging.getLogger("vesper.uwatch")

mainConfig = load_main_config()
cogConfig = mainConfig.get("uwatch", {})


class Config:
    GUILD_ID = mainConfig.get("guild_id")
    LOG_CHANNEL_ID = cogConfig.get("log_channel_id")


class UwatchRepository:
    @staticmethod
    async def get_all_applicants() -> list[dict]:
        async with Database.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT user_id, nick FROM whitelist_applicants")
                return await cur.fetchall()

    @staticmethod
    async def remove_applicant(user_id: int) -> int:
        async with Database.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute("DELETE FROM whitelist_applicants WHERE user_id = %s", (user_id,))
                return cur.rowcount


def buildAutoPurgeEmbed(discordUserId: int, minecraftNick: str, apiStatus: str | None = None) -> disnake.Embed:
    embed = disnake.Embed(
        title="Автоматическая очистка вайтлиста",
        description=(
            "Пользователь покинул Discord-сервер и был автоматически исключен.\n\n"
            f"**Discord ID:** `{discordUserId}`\n"
            f"**Minecraft Ник:** `{minecraftNick}`"
        ),
        color=0xE06C75,
        timestamp=datetime.now(timezone.utc),
    )
    if apiStatus:
        embed.add_field(name="API Ответ", value=f"```{apiStatus}```", inline=False)
    embed.set_footer(text="Uwatch")
    return embed


class UserWatchdog(commands.Cog):
    def __init__(self, botInstance: commands.Bot) -> None:
        self.botInstance = botInstance
        Database.bind(botInstance, id(self))

    async def cog_load(self) -> None:
        try:
            await Database.init()
        except Exception as err:
            logger.warning("Не удалось инициализировать пул БД при загрузке: %s", err)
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

        if not targetGuild.chunked:
            try:
                await targetGuild.chunk()
            except Exception as err:
                logger.warning("Не удалось выполнить chunk сервера: %s", err)

        applicants = await UwatchRepository.get_all_applicants()
        if not applicants:
            return 0

        purgedCount = 0

        for record in applicants:
            discordUserId = record.get("user_id")
            minecraftNick = record.get("nick")

            if not discordUserId or not minecraftNick:
                continue

            if targetGuild.get_member(int(discordUserId)) is not None:
                continue

            try:
                await targetGuild.fetch_member(int(discordUserId))
            except disnake.NotFound:
                await UwatchRepository.remove_applicant(int(discordUserId))
                apiResult = await api_whitelist_remove(minecraftNick)
                purgedCount += 1

                if feedbackChannel:
                    logEmbed = buildAutoPurgeEmbed(int(discordUserId), minecraftNick, apiResult)
                    await feedbackChannel.send(embed=logEmbed)

                await asyncio.sleep(0.5)
            except disnake.HTTPException:
                continue

        return purgedCount

    @commands.slash_command(
        name="checkusers",
        description="Проверить вайтлист и автоматически удалить покинувших сервер игроков",
    )
    async def manualAuditCommand(self, interaction: disnake.ApplicationCommandInteraction) -> None:
        if not interaction.author.guild_permissions.administrator:
            await interaction.response.send_message(
                "У вас нет прав администратора для выполнения этой команды.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        targetChannel = self.botInstance.get_channel(Config.LOG_CHANNEL_ID) or interaction.channel
        purgedTotal = await self.performWhitelistAudit(feedbackChannel=targetChannel)

        if purgedTotal > 0:
            await interaction.followup.send(
                f"Проверка завершена. Автоматически удалено пользователей: **{purgedTotal}**.",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                "Все игроки из вайтлиста присутствуют на сервере.",
                ephemeral=True,
            )


def setup(botInstance: commands.Bot) -> None:
    botInstance.add_cog(UserWatchdog(botInstance))
    logger.info("Модуль Uwatch загружен")
