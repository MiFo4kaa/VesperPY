from datetime import datetime, timezone
import logging
import re

import disnake
from disnake.ext import commands

from core.config import load_main_config, resolve_path
from core.yaml_storage import read_yaml, read_yaml_sync, update_yaml

logger = logging.getLogger("vesper.tickets")

mainConfig = load_main_config()
filesConfig = mainConfig.get("files", {})


class Config:
    MODERATOR_ROLE_ID = mainConfig.get("moderator_role_id")
    TICKETS_DB_PATH = resolve_path(filesConfig.get("tickets_db", "cache/tickets.yaml"))
    META_DB_PATH = resolve_path(filesConfig.get("tickets_meta", "cache/tickets_meta.yaml"))
    CONFIG_PATH = resolve_path(filesConfig.get("ticket_config", "tickets_config.yaml"))
    MESSAGE_ID_PATH = resolve_path(filesConfig.get("ticket_message_id_file", "cache/ticket_message_id.txt"))
    ASSETS_PATH = resolve_path(filesConfig.get("assets_path", "assets"))


def loadTicketConfigSync() -> dict:
    return read_yaml_sync(Config.CONFIG_PATH)


async def loadTicketConfig() -> dict:
    return await read_yaml(Config.CONFIG_PATH)


async def getNextTicketNumber() -> int:
    def _increment(metaData: dict) -> int:
        nextCounter = int(metaData.get("counter", 0)) + 1
        metaData["counter"] = nextCounter
        return nextCounter

    return await update_yaml(Config.META_DB_PATH, _increment)


def hasStaffPermissions(member: disnake.Member | disnake.User, moderatorRoleId: int | None) -> bool:
    if not isinstance(member, disnake.Member):
        return False
    if member.guild_permissions.administrator:
        return True
    if moderatorRoleId:
        return any(role.id == int(moderatorRoleId) for role in member.roles)
    return False


async def resolveCreatorId(ticketChannel: disnake.TextChannel) -> int | None:
    ticketsDb = await read_yaml(Config.TICKETS_DB_PATH)
    entry = ticketsDb.get(str(ticketChannel.id), {})
    creatorId = entry.get("creator_id")
    if creatorId is not None:
        return int(creatorId)
    if ticketChannel.topic:
        topicMatch = re.search(r"\((\d+)\)\s*$", ticketChannel.topic)
        if topicMatch:
            return int(topicMatch.group(1))
    return None


async def resolveGuildMember(guild: disnake.Guild, userId: int | None) -> disnake.Member | None:
    if userId is None:
        return None
    member = guild.get_member(userId)
    if member is not None:
        return member
    try:
        return await guild.fetch_member(userId)
    except (disnake.NotFound, disnake.HTTPException):
        return None


async def createTicketFromSubmission(
    interaction: disnake.ModalInteraction,
    categoryTitle: str,
    formData: dict[str, str],
) -> None:
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    ticketAuthor = interaction.author

    if not guild:
        await interaction.followup.send("Ошибка: команда доступна только на сервере.", ephemeral=True)
        return

    ticketNumber = await getNextTicketNumber()
    channelName = f"ticket-{str(ticketNumber).zfill(4)}"

    appConfig = await loadTicketConfig()
    moderatorRoleId = appConfig.get("moderator_role_id") or Config.MODERATOR_ROLE_ID
    targetCategoryId = appConfig.get("ticket_category_id")

    channelOverwrites = {
        guild.default_role: disnake.PermissionOverwrite(view_channel=False),
        ticketAuthor: disnake.PermissionOverwrite(view_channel=True, send_messages=True, read_messages=True),
    }

    moderatorRole = guild.get_role(int(moderatorRoleId)) if moderatorRoleId else None
    if moderatorRole:
        channelOverwrites[moderatorRole] = disnake.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_messages=True,
        )

    targetCategory = None
    if targetCategoryId:
        targetCategory = guild.get_channel(int(targetCategoryId))
    elif interaction.channel and interaction.channel.category:
        targetCategory = interaction.channel.category

    ticketChannel = await guild.create_text_channel(
        name=channelName,
        overwrites=channelOverwrites,
        category=targetCategory,
        topic=f"Тикет #{ticketNumber} | Автор: {ticketAuthor} ({ticketAuthor.id})",
    )

    channelKey = str(ticketChannel.id)
    ticketEntry = {
        "ticket_number": ticketNumber,
        "creator_id": ticketAuthor.id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "ticket_type": categoryTitle,
        "channel_category_id": ticketChannel.category.id if ticketChannel.category else None,
    }

    def _store_ticket(db: dict) -> None:
        db[channelKey] = ticketEntry

    await update_yaml(Config.TICKETS_DB_PATH, _store_ticket)

    welcomeEmbed = disnake.Embed(
        description="Скоро вам ответит администрация,\nдля помощи с вашей проблемой",
        color=0x4F3D74,
    )

    formattedDetails = "\n\n".join(f"{fieldKey}:\n{fieldValue}" for fieldKey, fieldValue in formData.items())
    detailsEmbed = disnake.Embed(
        title=categoryTitle,
        description=f"```\n{formattedDetails}\n```",
        color=0xA49B59,
    )

    closeActionView = TicketCloseView()
    pingContent = f"{ticketAuthor.mention}, спасибо что обратились в поддержку"

    await ticketChannel.send(
        content=pingContent,
        embeds=[welcomeEmbed, detailsEmbed],
        view=closeActionView,
    )

    normalizedCategory = categoryTitle.lower()
    if normalizedCategory == "смена ника":
        hintEmbed = disnake.Embed(
            description="Перед сменой ника, пожалуйста убедитесь,\nчто вы выложили все вещи из инвентаря на старом аккаунте",
            color=0xA45959,
        )
        await ticketChannel.send(embed=hintEmbed)
    elif normalizedCategory == "создать поселение":
        hintEmbed = disnake.Embed(
            description="Вы на верном пути!\nВам осталось скинуть флаг и границы вашего поселения в данный чат",
            color=0x59A46B,
        )
        await ticketChannel.send(embed=hintEmbed)

    await interaction.followup.send(f"Тикет создан: {ticketChannel.mention}", ephemeral=True)


class GenericModal(disnake.ui.Modal):
    def __init__(self, categoryTitle: str):
        self.categoryTitle = categoryTitle
        components = [
            disnake.ui.TextInput(
                label="Описание",
                style=disnake.TextInputStyle.paragraph,
                placeholder="Подробно опишите вашу проблему/вопрос",
                custom_id="issue_description",
                required=True,
                max_length=4000,
            )
        ]
        super().__init__(
            title=categoryTitle[:45],
            components=components,
            custom_id=f"ticket_modal_generic_{categoryTitle}",
        )

    async def callback(self, interaction: disnake.ModalInteraction):
        issueDescription = interaction.text_values["issue_description"]
        await createTicketFromSubmission(interaction, self.categoryTitle, {"Описание": issueDescription})


class ReportModal(disnake.ui.Modal):
    def __init__(self):
        components = [
            disnake.ui.TextInput(
                label="Ник игрока",
                placeholder="Ник нарушителя",
                custom_id="target_nickname",
                required=True,
                max_length=100,
            ),
            disnake.ui.TextInput(
                label="Детали инцидента",
                style=disnake.TextInputStyle.paragraph,
                placeholder="Детальное описание происшествия",
                custom_id="incident_details",
                required=True,
                max_length=3000,
            ),
            disnake.ui.TextInput(
                label="Время и доказательства",
                placeholder="<логи/видео/скрины> 18:00",
                custom_id="incident_evidence",
                required=False,
                max_length=500,
            ),
        ]
        super().__init__(title="Репорт на игрока", components=components, custom_id="ticket_modal_report")

    async def callback(self, interaction: disnake.ModalInteraction):
        formData = {
            "Ник игрока": interaction.text_values["target_nickname"],
            "Детали инцидента": interaction.text_values["incident_details"],
            "Время и доказательства": interaction.text_values.get("incident_evidence") or "Не указано",
        }
        await createTicketFromSubmission(interaction, "Репорт на игрока", formData)


class NicknameModal(disnake.ui.Modal):
    def __init__(self):
        components = [
            disnake.ui.TextInput(
                label="Старый никнейм",
                placeholder="Старый никнейм",
                custom_id="old_nickname",
                required=True,
                max_length=100,
            ),
            disnake.ui.TextInput(
                label="Новый никнейм",
                placeholder="Новый никнейм",
                custom_id="new_nickname",
                required=True,
                max_length=100,
            ),
        ]
        super().__init__(title="Смена ника", components=components, custom_id="ticket_modal_nickname")

    async def callback(self, interaction: disnake.ModalInteraction):
        formData = {
            "Старый никнейм": interaction.text_values["old_nickname"],
            "Новый никнейм": interaction.text_values["new_nickname"],
        }
        await createTicketFromSubmission(interaction, "Смена ника", formData)


class SettlementModal(disnake.ui.Modal):
    def __init__(self):
        components = [
            disnake.ui.TextInput(
                label="Название поселения",
                placeholder="Название",
                custom_id="settlement_name",
                required=True,
                max_length=100,
            ),
            disnake.ui.TextInput(
                label="Ники управляющих",
                placeholder="Ники через запятую",
                custom_id="settlement_leaders",
                required=True,
                max_length=300,
            ),
            disnake.ui.TextInput(
                label="Ники жителей",
                style=disnake.TextInputStyle.paragraph,
                placeholder="Список ников жителей",
                custom_id="settlement_residents",
                required=False,
                max_length=2000,
            ),
            disnake.ui.TextInput(
                label="Краткое описание",
                style=disnake.TextInputStyle.paragraph,
                placeholder="Краткое описание поселения",
                custom_id="settlement_summary",
                required=False,
                max_length=2000,
            ),
        ]
        super().__init__(title="Создание поселения", components=components, custom_id="ticket_modal_settlement")

    async def callback(self, interaction: disnake.ModalInteraction):
        formData = {
            "Название поселения": interaction.text_values["settlement_name"],
            "Ники управляющих": interaction.text_values["settlement_leaders"],
            "Ники жителей": interaction.text_values.get("settlement_residents") or "Не указаны",
            "Краткое описание": interaction.text_values.get("settlement_summary") or "Отсутствует",
        }
        await createTicketFromSubmission(interaction, "Создать поселение", formData)


class TicketCategorySelect(disnake.ui.Select):
    def __init__(self):
        appConfig = loadTicketConfigSync()
        categoriesDict = appConfig.get("categories", {})

        selectOptions = [
            disnake.SelectOption(
                label=data.get("label", key),
                value=key,
                description=data.get("description", ""),
                emoji=data.get("emoji"),
            )
            for key, data in categoriesDict.items()
        ]

        if not selectOptions:
            selectOptions = [disnake.SelectOption(label="Другое", value="other")]

        super().__init__(
            placeholder="Выберите категорию вашего вопроса...",
            min_values=1,
            max_values=1,
            options=selectOptions,
            custom_id="ticket_main_select",
        )

    async def callback(self, interaction: disnake.MessageInteraction):
        selectedKey = self.values[0]
        appConfig = await loadTicketConfig()
        categoryInfo = appConfig.get("categories", {}).get(selectedKey, {})

        modalType = categoryInfo.get("modal", "generic")
        categoryLabel = categoryInfo.get("label", selectedKey)

        if modalType == "generic":
            await interaction.response.send_modal(GenericModal(categoryLabel))
        elif modalType == "report":
            await interaction.response.send_modal(ReportModal())
        elif modalType == "settlement":
            await interaction.response.send_modal(SettlementModal())
        elif modalType == "nickname":
            await interaction.response.send_modal(NicknameModal())
        else:
            await interaction.response.send_message("Неизвестный тип тикета.", ephemeral=True)


class TicketCreateView(disnake.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketCategorySelect())


class TicketCloseView(disnake.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @disnake.ui.button(label="Закрыть", style=disnake.ButtonStyle.gray, emoji="🔒", custom_id="ticket_close_button")
    async def closeTicket(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        ticketChannel = interaction.channel
        if not interaction.guild or not isinstance(ticketChannel, disnake.TextChannel):
            await interaction.response.send_message("Канал тикета не найден.", ephemeral=True)
            return

        appConfig = await loadTicketConfig()
        moderatorRoleId = appConfig.get("moderator_role_id") or Config.MODERATOR_ROLE_ID
        creatorId = await resolveCreatorId(ticketChannel)
        isStaff = hasStaffPermissions(interaction.author, moderatorRoleId)

        if not isStaff and (creatorId is None or interaction.author.id != creatorId):
            await interaction.response.send_message("У вас нет прав для закрытия этого тикета.", ephemeral=True)
            return

        await interaction.response.defer()

        creatorMember = await resolveGuildMember(interaction.guild, creatorId)
        if creatorMember:
            try:
                await ticketChannel.set_permissions(
                    creatorMember,
                    overwrite=disnake.PermissionOverwrite(view_channel=False),
                )
            except disnake.HTTPException as err:
                logger.warning("Не удалось скрыть тикет %s от автора: %s", ticketChannel.id, err)

        await ticketChannel.send("Тикет закрыт. Выберите действие ниже:", view=ReopenDeleteView())


class ReopenDeleteView(disnake.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @disnake.ui.button(label="Открыть", style=disnake.ButtonStyle.gray, emoji="🔓", custom_id="ticket_reopen")
    async def reopenTicket(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        ticketChannel = interaction.channel
        if not interaction.guild or not isinstance(ticketChannel, disnake.TextChannel):
            await interaction.response.send_message("Канал тикета не найден.", ephemeral=True)
            return

        appConfig = await loadTicketConfig()
        moderatorRoleId = appConfig.get("moderator_role_id") or Config.MODERATOR_ROLE_ID
        if not hasStaffPermissions(interaction.author, moderatorRoleId):
            await interaction.response.send_message("Только модерация может переоткрыть тикет.", ephemeral=True)
            return

        creatorId = await resolveCreatorId(ticketChannel)
        creatorMember = await resolveGuildMember(interaction.guild, creatorId)
        if creatorMember:
            try:
                await ticketChannel.set_permissions(
                    creatorMember,
                    overwrite=disnake.PermissionOverwrite(view_channel=True, send_messages=True, read_messages=True),
                )
            except disnake.HTTPException as ex:
                await interaction.response.send_message(f"Не удалось обновить права: {ex}", ephemeral=True)
                return

        await interaction.response.defer()

        try:
            await interaction.message.delete()
        except disnake.HTTPException:
            pass

        if creatorId:
            await ticketChannel.send(f"<@{creatorId}>, тикет снова открыт.")
        else:
            await ticketChannel.send("Тикет снова открыт.")

    @disnake.ui.button(label="Удалить", style=disnake.ButtonStyle.red, emoji="🗑️", custom_id="ticket_delete")
    async def deleteTicket(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        ticketChannel = interaction.channel
        if not interaction.guild or not isinstance(ticketChannel, disnake.TextChannel):
            await interaction.response.send_message("Канал уже удален.", ephemeral=True)
            return

        appConfig = await loadTicketConfig()
        moderatorRoleId = appConfig.get("moderator_role_id") or Config.MODERATOR_ROLE_ID
        if not hasStaffPermissions(interaction.author, moderatorRoleId):
            await interaction.response.send_message("Только модерация может удалять тикеты.", ephemeral=True)
            return

        await interaction.response.defer()

        channelKey = str(ticketChannel.id)
        await update_yaml(Config.TICKETS_DB_PATH, lambda db: db.pop(channelKey, None))

        try:
            await ticketChannel.delete()
        except disnake.HTTPException as err:
            logger.warning("Ошибка удаления канала тикета %s: %s", channelKey, err)


class TicketsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.isPersistentViewRestored = False

    @commands.slash_command(name="tickets", description="Создать сообщение для открытия тикетов")
    async def spawnTicketsPanel(self, ctx: disnake.ApplicationCommandInteraction):
        if not ctx.author.guild_permissions.administrator:
            await ctx.response.send_message("У вас нет прав администратора.", ephemeral=True)
            return

        await ctx.response.defer(ephemeral=True)

        ticketsImageFile = Config.ASSETS_PATH / "TICKETS.png"
        ticketsThumbnail = disnake.File(str(ticketsImageFile), filename="TICKETS.png")
        categorySelect = TicketCategorySelect()

        ticketContainer = disnake.ui.Container(
            disnake.ui.TextDisplay(
                content="## Нужна помощь?\nВыберите категорию вашего вопроса и подробно опишите вашу проблему"
            ),
            disnake.ui.Separator(divider=True),
            disnake.ui.MediaGallery(
                disnake.MediaGalleryItem(
                    media="attachment://TICKETS.png",
                    description="Нужна помощь?",
                )
            ),
            disnake.ui.Separator(divider=True),
            disnake.ui.ActionRow(categorySelect),
            accent_colour=disnake.Colour(0x4F3D74),
        )

        panelMessage = await ctx.channel.send(file=ticketsThumbnail, components=[ticketContainer])
        Config.MESSAGE_ID_PATH.parent.mkdir(parents=True, exist_ok=True)
        Config.MESSAGE_ID_PATH.write_text(str(panelMessage.id), encoding="utf-8")
        await ctx.followup.send("Панель тикетов успешно создана.", ephemeral=True)

    @commands.Cog.listener()
    async def on_connect(self):
        if self.isPersistentViewRestored:
            return
        self.bot.add_view(TicketCreateView())
        self.bot.add_view(TicketCloseView())
        self.bot.add_view(ReopenDeleteView())
        self.isPersistentViewRestored = True


def setup(bot: commands.Bot):
    bot.add_cog(TicketsCog(bot))
    logger.info("Модуль Tickets загружен")
