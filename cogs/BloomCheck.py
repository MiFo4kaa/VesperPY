import asyncio
from datetime import time, timezone
import logging

import disnake
from disnake.ext import commands, tasks

from core.config import load_main_config
from core.database import Database
from core.http import api_fetch_bloom_nicks

logger = logging.getLogger("vesper.bloom")

mainConfig = load_main_config()
cogConfig = mainConfig.get("bloom", {})


class Config:
    GUILD_ID = mainConfig.get("guild_id")
    BLOOM_ROLE_ID = cogConfig.get("role_id")


class BloomRepository:
    @staticmethod
    async def getUsersByNicks(targetNicks: list[str]) -> dict[str, int]:
        cleanedNicks = [nickItem.strip() for nickItem in targetNicks if nickItem and nickItem.strip()]
        if not cleanedNicks:
            return {}

        queryPlaceholders = ", ".join(["%s"] * len(cleanedNicks))
        queryString = f"SELECT user_id, nick FROM whitelist_applicants WHERE nick IN ({queryPlaceholders})"

        async with Database.acquire() as dbConnection:
            async with dbConnection.cursor() as dbCursor:
                await dbCursor.execute(queryString, tuple(cleanedNicks))
                resultRows = await dbCursor.fetchall()
                return {
                    rowItem["nick"].lower(): int(rowItem["user_id"])
                    for rowItem in resultRows
                    if rowItem.get("user_id") and rowItem.get("nick")
                }


class BloomSync(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        Database.bind(bot, id(self))

    async def cog_load(self) -> None:
        try:
            await Database.init()
        except Exception as err:
            logger.warning("Не удалось инициализировать пул БД при загрузке: %s", err)
        if not self.dailyBloomSyncTask.is_running():
            self.dailyBloomSyncTask.start()

    def cog_unload(self) -> None:
        self.dailyBloomSyncTask.cancel()
        Database.unbind(id(self))
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(Database.close())
        except RuntimeError:
            pass

    @tasks.loop(time=time(hour=23, minute=0, second=0, tzinfo=timezone.utc))
    async def dailyBloomSyncTask(self) -> None:
        await self.bot.wait_until_ready()
        await self.syncBloomRoles()

    async def syncBloomRoles(self) -> tuple[int, int]:
        targetGuild = self.bot.get_guild(Config.GUILD_ID)
        if not targetGuild:
            return 0, 0

        bloomRole = targetGuild.get_role(Config.BLOOM_ROLE_ID)
        if not bloomRole:
            return 0, 0

        apiNicks = await api_fetch_bloom_nicks()
        if apiNicks is None:
            return 0, 0

        nickToUserId = await BloomRepository.getUsersByNicks(apiNicks)

        targetBloomUserIds: set[int] = set(nickToUserId.values())
        currentRoleMembers = {guildMember.id: guildMember for guildMember in bloomRole.members}
        currentRoleUserIds: set[int] = set(currentRoleMembers.keys())

        userIdsToAdd = targetBloomUserIds - currentRoleUserIds
        userIdsToRemove = currentRoleUserIds - targetBloomUserIds

        addedCount = 0
        removedCount = 0

        for targetUserId in userIdsToAdd:
            targetMember = targetGuild.get_member(targetUserId)
            if not targetMember:
                try:
                    targetMember = await targetGuild.fetch_member(targetUserId)
                except (disnake.NotFound, disnake.HTTPException):
                    continue

            try:
                await targetMember.add_roles(bloomRole, reason="Bloom sync: active subscription")
                addedCount += 1
                await asyncio.sleep(0.3)
            except (disnake.Forbidden, disnake.HTTPException):
                continue

        for targetUserId in userIdsToRemove:
            targetMember = currentRoleMembers.get(targetUserId)
            if not targetMember:
                targetMember = targetGuild.get_member(targetUserId)
                if not targetMember:
                    try:
                        targetMember = await targetGuild.fetch_member(targetUserId)
                    except (disnake.NotFound, disnake.HTTPException):
                        continue

            try:
                await targetMember.remove_roles(bloomRole, reason="Bloom sync: subscription expired")
                removedCount += 1
                await asyncio.sleep(0.3)
            except (disnake.Forbidden, disnake.HTTPException):
                continue

        return addedCount, removedCount

    @commands.slash_command(
        name="syncbloom",
        description="Принудительно синхронизировать роли Bloom с сервером",
    )
    async def manualBloomSync(self, commandInteraction: disnake.ApplicationCommandInteraction) -> None:
        if not commandInteraction.author.guild_permissions.administrator:
            await commandInteraction.response.send_message(
                "У вас нет прав администратора для выполнения этой команды.",
                ephemeral=True,
            )
            return

        await commandInteraction.response.defer(ephemeral=True)

        addedTotal, removedTotal = await self.syncBloomRoles()

        await commandInteraction.followup.send(
            f"Синхронизация завершена.\n"
            f"• Выдано ролей: **{addedTotal}**\n"
            f"• Снято ролей: **{removedTotal}**",
            ephemeral=True,
        )


def setup(bot: commands.Bot):
    bot.add_cog(BloomSync(bot))
    logger.info("Модуль BloomCheck загружен")
