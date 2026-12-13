import asyncio
from datetime import datetime, timezone
import logging
import re

import disnake
from disnake.ext import commands

from core.config import load_main_config, resolve_path
from core.database import Database
from core.http import api_whitelist_add

logger = logging.getLogger("vesper.whitelist")

NICK_PATTERN = re.compile(r"^[A-Za-z0-9_]{3,16}$")

mainConfig = load_main_config()
cogConfig = mainConfig.get("whitelist", {})


class Config:
    ADMIN_USER_ID = mainConfig.get("admin_user_id")
    GUILD_ID = mainConfig.get("guild_id", 947609711845462116)
    REVIEW_CHANNEL_ID = cogConfig.get("review_channel_id")
    HELP_CHANNEL_ID = cogConfig.get("help_channel_id", 1372989355970265270)

    rolesConfig = cogConfig.get("roles", {})
    ROLE_APPLICATION_SUBMITTED = rolesConfig.get("application_submitted")
    ROLE_WHITELISTED = rolesConfig.get("whitelisted")
    ROLE_UNVERIFIED = rolesConfig.get("unverified")
    MODERATOR_ROLE_ID = mainConfig.get("moderator_role_id")

    filesConfig = mainConfig.get("files", {})
    ASSETS_PATH = resolve_path(filesConfig.get("assets_path", "assets"))


class WhitelistRepository:
    @staticmethod
    async def get_nick_owner(nick: str) -> int | None:
        async with Database.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT user_id FROM whitelist_applicants WHERE nick = %s LIMIT 1",
                    (nick,),
                )
                row = await cur.fetchone()
                if row and row.get("user_id") is not None:
                    return int(row["user_id"])
                return None

    @staticmethod
    async def save_player_info(
        nick: str,
        raw_age: str,
        source_info: str,
        join_reason: str,
        bio_info: str,
    ) -> None:
        async with Database.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO player_info (player, age, join_reason, source_info, bio, timestamp)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        age = VALUES(age),
                        join_reason = VALUES(join_reason),
                        source_info = VALUES(source_info),
                        bio = VALUES(bio),
                        timestamp = VALUES(timestamp)
                    """,
                    (nick, raw_age, join_reason, source_info, bio_info, datetime.now().timestamp()),
                )

    @staticmethod
    async def approve_application(
        message_id: int,
        user_id: int,
        nick: str,
        raw_age: str,
        source_info: str,
        join_reason: str,
        bio_info: str,
    ) -> None:
        async with Database.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO whitelist_applicants (message_id, user_id, nick)
                    VALUES (%s, %s, %s)
                    ON DUPLICATE KEY UPDATE user_id = VALUES(user_id), nick = VALUES(nick)
                    """,
                    (message_id, user_id, nick),
                )
                await cur.execute(
                    """
                    INSERT INTO player_info (player, age, join_reason, source_info, bio, timestamp)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        age = VALUES(age),
                        join_reason = VALUES(join_reason),
                        source_info = VALUES(source_info),
                        bio = VALUES(bio),
                        timestamp = VALUES(timestamp)
                    """,
                    (nick, raw_age, join_reason, source_info, bio_info, datetime.now().timestamp()),
                )

    @staticmethod
    async def delete_application(message_id: int) -> None:
        async with Database.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "DELETE FROM whitelist_applicants WHERE message_id = %s",
                    (message_id,),
                )

    @staticmethod
    async def get_application(message_id: int) -> dict | None:
        async with Database.acquire() as conn:
            async with conn.cursor() as cur:
                query = """
                SELECT
                    w.message_id,
                    w.user_id,
                    w.nick,
                    p.age,
                    p.join_reason,
                    p.source_info,
                    p.bio,
                    p.timestamp
                FROM whitelist_applicants w
                LEFT JOIN player_info p ON w.nick = p.player
                WHERE w.message_id = %s
                """
                await cur.execute(query, (message_id,))
                return await cur.fetchone()


def hasModerationAccess(member: disnake.Member | disnake.User) -> bool:
    if not isinstance(member, disnake.Member):
        return False
    if member.guild_permissions.administrator:
        return True
    return any(role.id == Config.MODERATOR_ROLE_ID for role in member.roles)


async def resolveGuildMember(guild: disnake.Guild, user_id: int) -> disnake.Member | None:
    member = guild.get_member(user_id)
    if member is not None:
        return member
    try:
        return await guild.fetch_member(user_id)
    except (disnake.NotFound, disnake.HTTPException):
        return None


def calculateAccountAge(createdAt: datetime) -> tuple[int, str]:
    delta = datetime.now(timezone.utc) - createdAt
    totalDays = delta.days
    years = totalDays // 365
    months = (totalDays % 365) // 30

    if years > 0:
        formattedAge = f"{years} г. {months} мес."
    elif months > 0:
        formattedAge = f"{months} мес."
    else:
        formattedAge = f"{totalDays} дн."

    return totalDays, formattedAge


def createApplicationContainer(
    applicantUser: disnake.User | disnake.Member,
    minecraftNick: str,
    rawAge: str,
    sourceInfo: str,
    joinReason: str,
    bioInfo: str,
    accountAgeFormatted: str,
    isAutoRejected: bool = False,
) -> disnake.ui.Container:
    applicationDetails = (
        f"**Ваш никнейм в майнкрафте:**\n{minecraftNick}\n\n"
        f"**Сколько вам полных лет?**\n{rawAge}\n\n"
        f"**Откуда вы узнали о нашем сервере?**\n{sourceInfo}\n\n"
        f"**Чем вас заинтересовал наш сервер?**\n{joinReason}\n\n"
        f"**Расскажите о себе:**\n{bioInfo}\n"
    )

    if not isAutoRejected:
        contentMessage = f"## Заявка от {applicantUser.display_name}\nUser: {applicantUser.mention}\n||Ping: <@&{Config.MODERATOR_ROLE_ID}>||"
    else:
        contentMessage = f"## Заявка от {applicantUser.display_name}\nUser: {applicantUser.mention}"

    containerComponents = [
        disnake.ui.Section(
            disnake.ui.TextDisplay(content=contentMessage),
            accessory=disnake.ui.Thumbnail(media=applicantUser.display_avatar.url),
        ),
        disnake.ui.Separator(divider=True),
        disnake.ui.TextDisplay(content=applicationDetails),
        disnake.ui.Separator(divider=False),
        disnake.ui.TextDisplay(content=f"-# Возраст аккаунта: {accountAgeFormatted}"),
    ]

    if not isAutoRejected:
        containerComponents.extend([
            disnake.ui.Separator(divider=True),
            disnake.ui.ActionRow(
                disnake.ui.Button(
                    label="Принять",
                    style=disnake.ButtonStyle.green,
                    custom_id="accept_button",
                ),
                disnake.ui.Button(
                    label="Отклонить",
                    style=disnake.ButtonStyle.red,
                    custom_id="decline_button",
                ),
            ),
        ])
        accentColour = disnake.Colour(0xA49B59)
    else:
        accentColour = disnake.Colour(0xA45959)

    return disnake.ui.Container(*containerComponents, accent_colour=accentColour)


def _collectComponentTexts(components) -> list[str]:
    texts: list[str] = []
    for comp in components or []:
        content = getattr(comp, "content", None)
        if isinstance(content, str) and content:
            texts.append(content)
        nested = getattr(comp, "children", None)
        if nested is None:
            nested = getattr(comp, "components", None)
        if nested:
            texts.extend(_collectComponentTexts(nested))
    return texts


def extractApplicationFromMessage(message: disnake.Message) -> dict | None:
    texts = _collectComponentTexts(getattr(message, "components", None))
    if not texts:
        return None

    fullText = "\n".join(texts)
    userMatch = re.search(r"User:\s*<@!?(\d+)>", fullText)
    if not userMatch:
        return None

    userId = int(userMatch.group(1))

    detailsText = next((t for t in texts if "**Ваш никнейм в майнкрафте:**" in t), None)
    if not detailsText:
        return None

    pattern = (
        r"\*\*Ваш никнейм в майнкрафте:\*\*\n(.*?)"
        r"\n\n\*\*Сколько вам полных лет\?\*\*\n(.*?)"
        r"\n\n\*\*Откуда вы узнали о нашем сервере\?\*\*\n(.*?)"
        r"\n\n\*\*Чем вас заинтересовал наш сервер\?\*\*\n(.*?)"
        r"\n\n\*\*Расскажите о себе:\*\*\n?(.*)\Z"
    )
    match = re.search(pattern, detailsText.strip(), flags=re.DOTALL)
    if not match:
        return None

    nick, age, sourceInfo, joinReason, bio = (g.strip() for g in match.groups())
    if not nick:
        return None

    return {
        "message_id": message.id,
        "user_id": userId,
        "nick": nick,
        "age": age,
        "source_info": sourceInfo,
        "join_reason": joinReason,
        "bio": bio,
    }


class RecruitementModal(disnake.ui.Modal):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        modalComponents = [
            disnake.ui.TextInput(
                label="Ваш никнейм в майнкрафте:",
                custom_id="minecraftNick",
                min_length=3,
                max_length=16,
                required=True,
            ),
            disnake.ui.TextInput(
                label="Сколько вам полных лет?",
                custom_id="userAge",
                max_length=50,
                required=True,
            ),
            disnake.ui.TextInput(
                label="Откуда вы узнали о нашем сервере?",
                custom_id="sourceInfo",
                max_length=500,
                required=True,
            ),
            disnake.ui.TextInput(
                label="Чем вас заинтересовал наш сервер?",
                style=disnake.TextInputStyle.long,
                custom_id="joinReason",
                max_length=1500,
                required=True,
            ),
            disnake.ui.TextInput(
                label="Расскажите о себе:",
                style=disnake.TextInputStyle.long,
                custom_id="bioInfo",
                max_length=1500,
                required=True,
            ),
        ]
        super().__init__(
            title="Подать заявку в вайтлист",
            components=modalComponents,
            custom_id="recruitementModal",
        )

    async def callback(self, modalInteraction: disnake.ModalInteraction) -> None:
        await modalInteraction.response.defer(ephemeral=True)

        applicantMember = modalInteraction.author
        minecraftNick = modalInteraction.text_values["minecraftNick"].strip()
        rawAge = modalInteraction.text_values["userAge"].strip()
        sourceInfo = modalInteraction.text_values["sourceInfo"].strip()
        joinReason = modalInteraction.text_values["joinReason"].strip()
        bioInfo = modalInteraction.text_values["bioInfo"].strip()

        if not NICK_PATTERN.fullmatch(minecraftNick):
            invalidEmbed = disnake.Embed(
                color=0xFF0000,
                title="Некорректный никнейм",
                description="Никнейм Minecraft должен содержать от 3 до 16 символов (латинские буквы, цифры и `_`).",
            )
            await modalInteraction.followup.send(embed=invalidEmbed, ephemeral=True)
            return

        try:
            existingOwnerId = await WhitelistRepository.get_nick_owner(minecraftNick)
        except Exception as err:
            logger.error("Ошибка проверки владельца ника %s: %s", minecraftNick, err)
            existingOwnerId = None

        if existingOwnerId is not None and existingOwnerId != applicantMember.id:
            existingMember = await resolveGuildMember(modalInteraction.guild, existingOwnerId)
            if existingMember is not None:
                takenEmbed = disnake.Embed(
                    color=0xFF0000,
                    title="Никнейм уже занят",
                    description="Этот никнейм уже привязан к другому участнику вайтлиста.",
                )
                await modalInteraction.followup.send(embed=takenEmbed, ephemeral=True)
                return

        ageMatch = re.search(r"\d+", rawAge)
        parsedAge = int(ageMatch.group()) if ageMatch else None

        accountDays, accountAgeFormatted = calculateAccountAge(applicantMember.created_at)
        isAutoRejected = accountDays <= 60 or (parsedAge is not None and parsedAge < 14)

        if not isAutoRejected:
            try:
                await applicantMember.edit(nick=minecraftNick)
            except disnake.Forbidden:
                pass

            pendingRole = modalInteraction.guild.get_role(Config.ROLE_APPLICATION_SUBMITTED)
            if pendingRole:
                await applicantMember.add_roles(pendingRole)

        confirmEmbed = disnake.Embed(
            color=0x3474EB,
            title="Заявка успешно отправлена!",
            description=f"{applicantMember.mention}, Вы успешно подали заявку в вайтлист!\nМы рассмотрим ее в ближайшее время.",
        )
        confirmEmbed.set_thumbnail(url=applicantMember.display_avatar.url)
        await modalInteraction.followup.send(embed=confirmEmbed, ephemeral=True)

        reviewContainer = createApplicationContainer(
            applicantUser=applicantMember,
            minecraftNick=minecraftNick,
            rawAge=rawAge,
            sourceInfo=sourceInfo,
            joinReason=joinReason,
            bioInfo=bioInfo,
            accountAgeFormatted=accountAgeFormatted,
            isAutoRejected=isAutoRejected,
        )

        reviewChannel = modalInteraction.guild.get_channel(Config.REVIEW_CHANNEL_ID)
        if reviewChannel is not None:
            roleMentions = (
                [disnake.Object(id=int(Config.MODERATOR_ROLE_ID))]
                if (not isAutoRejected and Config.MODERATOR_ROLE_ID)
                else False
            )
            await reviewChannel.send(
                components=[reviewContainer],
                allowed_mentions=disnake.AllowedMentions(everyone=False, users=True, roles=roleMentions),
            )

        if not isAutoRejected:
            try:
                await WhitelistRepository.save_player_info(
                    nick=minecraftNick,
                    raw_age=rawAge,
                    source_info=sourceInfo,
                    join_reason=joinReason,
                    bio_info=bioInfo,
                )
            except Exception as dbErr:
                logger.error("Ошибка сохранения анкеты игрока %s в БД: %s", minecraftNick, dbErr)
        else:
            try:
                await applicantMember.send("Ваша заявка была отклонена")
                await applicantMember.ban(reason="Заявка в whitelist была отклонена автоматически")
            except (disnake.Forbidden, disnake.HTTPException):
                pass


class RecruitementSelectView(disnake.ui.View):
    def __init__(self, bot: commands.Bot):
        super().__init__(timeout=None)
        self.bot = bot

    @disnake.ui.button(label="Подать заявку", row=0, style=disnake.ButtonStyle.gray, emoji="📩", custom_id="WL_button")
    async def openApplicationModal(self, button: disnake.ui.Button, interaction: disnake.Interaction):
        submittedRole = interaction.guild.get_role(Config.ROLE_APPLICATION_SUBMITTED)
        whitelistedRole = interaction.guild.get_role(Config.ROLE_WHITELISTED)

        if submittedRole in interaction.author.roles:
            errorEmbed = disnake.Embed(
                color=0xFF0000,
                title="Заявка не была отправлена",
                description=(
                    f"{interaction.author.mention}, вы уже подали заявку в whitelist\n"
                    f"*Если вы хотите что-то дополнить или изменить в заявке, напишите в* <#{Config.HELP_CHANNEL_ID}>"
                ),
            )
            errorEmbed.set_thumbnail(url=interaction.author.display_avatar.url)
            await interaction.response.send_message(embed=errorEmbed, ephemeral=True)
            return

        if whitelistedRole in interaction.author.roles:
            errorEmbed = disnake.Embed(
                color=0xFF0000,
                title="Заявка не была отправлена",
                description=f"{interaction.author.mention}, вы уже находитесь в вайтлисте",
            )
            errorEmbed.set_thumbnail(url=interaction.author.display_avatar.url)
            await interaction.response.send_message(embed=errorEmbed, ephemeral=True)
            return

        await interaction.response.send_modal(RecruitementModal(self.bot))


class DecideView(disnake.ui.View):
    def __init__(self, bot: commands.Bot):
        super().__init__(timeout=None)
        self.bot = bot

    @disnake.ui.button(label="Принять", row=0, style=disnake.ButtonStyle.green, custom_id="accept_button")
    async def acceptApplication(self, button: disnake.ui.Button, interaction: disnake.Interaction):
        if not hasModerationAccess(interaction.author):
            await interaction.response.send_message("У вас нет прав для рассмотрения заявок.", ephemeral=True)
            return

        await interaction.response.defer()

        app_data = extractApplicationFromMessage(interaction.message)
        if not app_data:
            app_data = await WhitelistRepository.get_application(interaction.message.id)

        if not app_data:
            await interaction.followup.send("Заявка не найдена.", ephemeral=True)
            return

        applicantId = int(app_data["user_id"])
        minecraftNick = str(app_data["nick"]).strip()

        if not NICK_PATTERN.fullmatch(minecraftNick):
            await interaction.followup.send(f"Некорректный формат ника `{minecraftNick}`.", ephemeral=True)
            return

        guild = interaction.guild
        existingOwnerId = await WhitelistRepository.get_nick_owner(minecraftNick)
        if existingOwnerId is not None and existingOwnerId != applicantId:
            ownerMember = await resolveGuildMember(guild, existingOwnerId)
            if ownerMember is not None:
                await interaction.followup.send(
                    f"Ник `{minecraftNick}` уже привязан к активному участнику <@{existingOwnerId}>.",
                    ephemeral=True,
                )
                return

        targetGuildMember = await resolveGuildMember(guild, applicantId)
        targetUser = targetGuildMember or await self.bot.fetch_user(applicantId)

        applicationDetails = (
            f"**Ваш никнейм в майнкрафте:**\n{minecraftNick}\n\n"
            f"**Сколько вам полных лет?**\n{app_data.get('age') or 'Не указан'}\n\n"
            f"**Откуда вы узнали о нашем сервере?**\n{app_data.get('source_info') or 'Не указано'}\n\n"
            f"**Чем вас заинтересовал наш сервер?**\n{app_data.get('join_reason') or 'Не указано'}\n\n"
            f"**Расскажите о себе:**\n{app_data.get('bio') or 'Не указан'}\n"
        )

        if targetGuildMember is None:
            leftContainer = disnake.ui.Container(
                disnake.ui.Section(
                    disnake.ui.TextDisplay(
                        content=f"## Заявка от {targetUser.display_name}\nUser: {targetUser.mention}"
                    ),
                    accessory=disnake.ui.Thumbnail(media=targetUser.display_avatar.url),
                ),
                disnake.ui.Separator(divider=True),
                disnake.ui.TextDisplay(content=applicationDetails),
                accent_colour=disnake.Colour(0xA45959),
            )
            await interaction.message.edit(components=[leftContainer])
            return

        await WhitelistRepository.approve_application(
            message_id=interaction.message.id,
            user_id=applicantId,
            nick=minecraftNick,
            raw_age=app_data.get("age") or "",
            source_info=app_data.get("source_info") or "",
            join_reason=app_data.get("join_reason") or "",
            bio_info=app_data.get("bio") or "",
        )

        apiSuccess = await api_whitelist_add(minecraftNick)

        logoFile = Config.ASSETS_PATH / "LOGO.gif"
        serverLogo = disnake.File(str(logoFile), filename="logo.gif")
        helpUrl = f"https://discord.com/channels/{Config.GUILD_ID}/{Config.HELP_CHANNEL_ID}"

        welcomeContainer = disnake.ui.Container(
            disnake.ui.Section(
                disnake.ui.TextDisplay(
                    content=f"## Добро пожаловать на Vespera!\n<@{applicantId}>, ваша заявка на whitelist была успешно принята - мы рады видеть вас на нашем сервере"
                ),
                accessory=disnake.ui.Thumbnail(media="attachment://logo.gif"),
            ),
            disnake.ui.Separator(divider=True),
            disnake.ui.TextDisplay(
                content=(
                    "## Как зайти на сервер?\n"
                    "**Айпи сервера:** play.vespera.fun\n"
                    "**Версия:** 1.21.11"
                )
            ),
            disnake.ui.Separator(divider=True),
            disnake.ui.TextDisplay(
                content=(
                    "## Основные команды на сервере:\n\n"
                    "> **!<сообщение>** - написать в глобальный чат\n"
                    "> **/m <ник> <сообщение>** - личное сообщение игроку\n"
                    "> **/sit** - присесть на поверхность\n\n"
                    "Команды, фишки и нововведения сервера:\n"
                )
            ),
            disnake.ui.ActionRow(
                disnake.ui.Button(
                    label="Вики",
                    style=disnake.ButtonStyle.url,
                    url="https://wiki.vespera.fun/",
                )
            ),
            disnake.ui.Separator(divider=True),
            disnake.ui.TextDisplay(
                content=(
                    "## Нужна помощь?\n\n"
                    "Если у вас возникли вопросы или проблемы на сервере\n"
                    "нажмите на кнопку ниже:\n"
                )
            ),
            disnake.ui.ActionRow(
                disnake.ui.Button(
                    label="Помощь",
                    style=disnake.ButtonStyle.red,
                    emoji="🆘",
                    url=helpUrl,
                )
            ),
            accent_colour=disnake.Colour(0x59A46B),
        )

        try:
            await targetUser.send(file=serverLogo, components=[welcomeContainer])
        except (disnake.Forbidden, disnake.HTTPException):
            pass

        rolesToAdd = [guild.get_role(Config.ROLE_WHITELISTED)]
        rolesToRemove = [
            guild.get_role(Config.ROLE_UNVERIFIED),
            guild.get_role(Config.ROLE_APPLICATION_SUBMITTED),
        ]
        await targetGuildMember.add_roles(*[r for r in rolesToAdd if r])
        await targetGuildMember.remove_roles(*[r for r in rolesToRemove if r])

        accentColour = disnake.Colour(0x59A46B) if apiSuccess else disnake.Colour(0xE09F3E)

        acceptedContainer = disnake.ui.Container(
            disnake.ui.Section(
                disnake.ui.TextDisplay(
                    content=f"## Заявка от {targetGuildMember.display_name}\nUser: {targetGuildMember.mention}"
                ),
                accessory=disnake.ui.Thumbnail(media=targetGuildMember.display_avatar.url),
            ),
            disnake.ui.Separator(divider=True),
            disnake.ui.TextDisplay(content=applicationDetails),
            accent_colour=accentColour,
        )

        await interaction.message.edit(components=[acceptedContainer])

    @disnake.ui.button(label="Отклонить", row=0, style=disnake.ButtonStyle.red, custom_id="decline_button")
    async def declineApplication(self, button: disnake.ui.Button, interaction: disnake.Interaction):
        if not hasModerationAccess(interaction.author):
            await interaction.response.send_message("У вас нет прав для рассмотрения заявок.", ephemeral=True)
            return

        await interaction.response.defer()

        app_data = extractApplicationFromMessage(interaction.message)
        if not app_data:
            app_data = await WhitelistRepository.get_application(interaction.message.id)

        if not app_data:
            await interaction.followup.send("Заявка не найдена.", ephemeral=True)
            return

        await WhitelistRepository.delete_application(interaction.message.id)

        applicantId = int(app_data["user_id"])
        minecraftNick = str(app_data["nick"]).strip()

        guild = interaction.guild
        targetGuildMember = await resolveGuildMember(guild, applicantId)
        targetUser = targetGuildMember or await self.bot.fetch_user(applicantId)

        applicationDetails = (
            f"**Ваш никнейм в майнкрафте:**\n{minecraftNick}\n\n"
            f"**Сколько вам полных лет?**\n{app_data.get('age') or 'Не указан'}\n\n"
            f"**Откуда вы узнали о нашем сервере?**\n{app_data.get('source_info') or 'Не указано'}\n\n"
            f"**Чем вас заинтересовал наш сервер?**\n{app_data.get('join_reason') or 'Не указано'}\n\n"
            f"**Расскажите о себе:**\n{app_data.get('bio') or 'Не указан'}\n"
        )

        declinedContainer = disnake.ui.Container(
            disnake.ui.Section(
                disnake.ui.TextDisplay(
                    content=f"## Заявка от {targetUser.display_name}\nUser: {targetUser.mention}"
                ),
                accessory=disnake.ui.Thumbnail(media=targetUser.display_avatar.url),
            ),
            disnake.ui.Separator(divider=True),
            disnake.ui.TextDisplay(content=applicationDetails),
            accent_colour=disnake.Colour(0xA45959),
        )

        await interaction.message.edit(components=[declinedContainer])

        if targetGuildMember is not None:
            try:
                await targetGuildMember.send("Ваша заявка была отклонена")
                await targetGuildMember.ban(reason="Заявка в whitelist была отклонена")
            except (disnake.Forbidden, disnake.HTTPException):
                pass


class Recruitement(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.persistentViewsRegistered = False
        Database.bind(bot, id(self))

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

    @commands.slash_command(description="Создать форму для подачи заявок в вайтлист")
    async def whitelist(self, ctx: disnake.ApplicationCommandInteraction):
        if ctx.author.id != Config.ADMIN_USER_ID:
            await ctx.send("У вас нет прав для выполнения этой команды.", ephemeral=True)
            return

        logoFile = Config.ASSETS_PATH / "LOGO.gif"
        serverLogo = disnake.File(str(logoFile), filename="logo.gif")

        whitelistContainer = disnake.ui.Container(
            disnake.ui.Section(
                disnake.ui.TextDisplay(
                    content="## Подать заявку в Whitelist\nПри нажатии на кнопку в конце сообщения,\nвы откроете форму для вашей заявки"
                ),
                accessory=disnake.ui.Thumbnail(media="attachment://logo.gif"),
            ),
            disnake.ui.Separator(divider=True),
            disnake.ui.TextDisplay(
                content=(
                    "### Правила подачи заявки\n\n"
                    "1. Вам должно быть не менее 14 лет\n"
                    "2. Ваш Discord аккаунт должен быть создан не менее 2 месяцев назад\n"
                    "3. Заявка должна быть заполнена полностью и адекватно, без шуток\n"
                    "4. Ваш профиль, аватарка, содержание заявки не должны нарушать правила сервера\n"
                    "5. Заявка подается только 1 раз и одним аккаунтом, создание твинков, альт аккаунтов запрещено и может привести к блокировке вашего основного аккаунта"
                )
            ),
            disnake.ui.Separator(divider=False),
            disnake.ui.ActionRow(
                disnake.ui.Button(
                    label="Подать заявку",
                    style=disnake.ButtonStyle.green,
                    custom_id="WL_button",
                    emoji="📩",
                )
            ),
            accent_colour=disnake.Colour(0x4F3D74),
        )

        await ctx.send(file=serverLogo, components=[whitelistContainer])

    @commands.Cog.listener()
    async def on_connect(self):
        if not self.persistentViewsRegistered:
            self.bot.add_view(RecruitementSelectView(self.bot))
            self.bot.add_view(DecideView(self.bot))
            self.persistentViewsRegistered = True


def setup(bot: commands.Bot):
    bot.add_cog(Recruitement(bot))
    logger.info("Модуль Whitelist загружен")
