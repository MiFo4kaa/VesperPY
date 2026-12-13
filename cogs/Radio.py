import logging
import time

import disnake
from disnake.ext import commands
import yaml

from core.config import load_main_config, resolve_path
from core.http import HttpClient
from core.yaml_storage import read_yaml, update_yaml

logger = logging.getLogger("vesper.radio")

mainConfig = load_main_config()
cogConfig = mainConfig.get("radio", {})
filesConfig = mainConfig.get("files", {})


class Config:
    COOLDOWN_SECONDS = int(cogConfig.get("cooldowntime", 3600))
    CONFIG_PATH = resolve_path(filesConfig.get("radio_config", "radio_config.yaml"))
    MESSAGE_ID_PATH = resolve_path(filesConfig.get("radio_message_id_file", "cache/radio_message_id.txt"))
    ASSETS_PATH = resolve_path(filesConfig.get("assets_path", "assets"))


async def loadRadioConfig() -> dict:
    return await read_yaml(Config.CONFIG_PATH)


def parseHexColor(hexString: str | None, defaultColor: int = 0x4F3D74) -> int:
    if not hexString:
        return defaultColor
    try:
        cleanHex = str(hexString).replace("#", "").strip()
        return int(cleanHex, 16)
    except ValueError:
        return defaultColor


def isValidHttpUrl(value: str | None) -> bool:
    if not value:
        return False
    stripped = value.strip().lower()
    return stripped.startswith("https://") or stripped.startswith("http://")


def findRadioStationUser(
    memberUser: disnake.User | disnake.Member,
    radiosDict: dict,
) -> tuple[str | None, dict | None]:
    userIdStr = str(memberUser.id)
    if userIdStr in radiosDict and isinstance(radiosDict[userIdStr], dict):
        return userIdStr, radiosDict[userIdStr]

    for stationKey, stationEntry in radiosDict.items():
        if not isinstance(stationEntry, dict):
            continue
        storedUserId = stationEntry.get("user_id")
        if storedUserId is not None and int(storedUserId) == memberUser.id:
            return stationKey, stationEntry

    for stationKey, stationEntry in radiosDict.items():
        if not isinstance(stationEntry, dict):
            continue
        if stationEntry.get("user_id") is None and stationKey == memberUser.name:
            return stationKey, stationEntry

    return None, None


def getRemainingCooldownSeconds(radioEntry: dict) -> int:
    lastPostTimestamp = radioEntry.get("last_post")
    if not lastPostTimestamp:
        return 0
    elapsedSeconds = time.time() - float(lastPostTimestamp)
    if elapsedSeconds < Config.COOLDOWN_SECONDS:
        return int(Config.COOLDOWN_SECONDS - elapsedSeconds)
    return 0


class RadioBroadcastModal(disnake.ui.Modal):
    def __init__(self):
        modalComponents = [
            disnake.ui.TextInput(
                label="Заголовок",
                placeholder="Заголовок (необязательно)",
                custom_id="news_title",
                required=False,
                max_length=256,
            ),
            disnake.ui.TextInput(
                label="Основной текст",
                style=disnake.TextInputStyle.paragraph,
                placeholder="Текст новости",
                custom_id="news_body",
                required=True,
                max_length=4000,
            ),
            disnake.ui.TextInput(
                label="Изображение (URL)",
                placeholder="https://...",
                custom_id="news_image_url",
                required=False,
                max_length=1024,
            ),
        ]
        super().__init__(
            title="Отправить новость в эфир",
            components=modalComponents,
            custom_id="radio_broadcast_modal",
        )

    async def callback(self, interaction: disnake.ModalInteraction):
        await interaction.response.defer(ephemeral=True)

        appConfig = await loadRadioConfig()
        radiosDict = appConfig.get("radios", {})

        stationUserKey, radioEntry = findRadioStationUser(interaction.author, radiosDict)
        if not radioEntry or not radioEntry.get("settlement"):
            await interaction.followup.send(
                "— Сигнал потерян. Пожалуйста, обратитесь к администрации.",
                ephemeral=True,
            )
            return

        remainingCooldown = getRemainingCooldownSeconds(radioEntry)
        if remainingCooldown > 0:
            remainingMinutes = max(1, remainingCooldown // 60)
            await interaction.followup.send(
                f"— Упс... Радиоэфир занят, ваша очередь будет через: {remainingMinutes}м",
                ephemeral=True,
            )
            return

        settlementName = radioEntry.get("settlement")
        embedColorHex = radioEntry.get("embed_col")
        flagUrl = radioEntry.get("flag_url")
        radioStationId = radioEntry.get("id")

        newsTitle = (interaction.text_values.get("news_title") or "").strip()
        newsBody = interaction.text_values.get("news_body")
        newsImageUrl = (interaction.text_values.get("news_image_url") or "").strip()

        if newsImageUrl and not isValidHttpUrl(newsImageUrl):
            await interaction.followup.send(
                "— Некорректная ссылка на изображение (используйте http:// или https://).",
                ephemeral=True,
            )
            return

        embedColor = parseHexColor(embedColorHex)
        broadcastEmbed = disnake.Embed(
            title=newsTitle if newsTitle else None,
            description=newsBody,
            color=embedColor,
        )

        if newsImageUrl:
            broadcastEmbed.set_image(url=newsImageUrl)

        postChannelId = appConfig.get("post_channel_id")
        webhookUrl = appConfig.get("webhook_url")
        pingRoleId = appConfig.get("ping_role_id")
        pingContent = f"<@&{pingRoleId}>" if pingRoleId else None
        allowedMentions = disnake.AllowedMentions(
            everyone=False,
            users=False,
            roles=[disnake.Object(id=int(pingRoleId))] if pingRoleId else False,
        )

        if webhookUrl:
            httpClientSession = await HttpClient.get_session()
            webhookInstance = disnake.Webhook.from_url(webhookUrl, session=httpClientSession)
            try:
                await webhookInstance.send(
                    avatar_url=flagUrl if isValidHttpUrl(flagUrl) else None,
                    username=f"{settlementName} / st. {radioStationId}",
                    content=pingContent,
                    embeds=[broadcastEmbed],
                    allowed_mentions=allowedMentions,
                    wait=True,
                )
            except Exception as ex:
                logger.error("Ошибка отправки радио webhook: %s", ex)
                await interaction.followup.send(f"— Помехи в работе webhook: {ex}", ephemeral=True)
                return
        else:
            if not postChannelId or not interaction.guild:
                await interaction.followup.send("— Не удалось найти нужную частоту", ephemeral=True)
                return

            targetChannel = interaction.guild.get_channel(int(postChannelId))
            if not targetChannel or not isinstance(targetChannel, disnake.TextChannel):
                await interaction.followup.send("— Не удалось найти нужную частоту", ephemeral=True)
                return

            await targetChannel.send(
                content=pingContent,
                embed=broadcastEmbed,
                allowed_mentions=allowedMentions,
            )

        if stationUserKey:
            nowTs = time.time()
            authorId = interaction.author.id
            authorName = interaction.author.name

            def _record_post(cfg: dict) -> None:
                stations = cfg.setdefault("radios", {})
                current = stations.get(stationUserKey)
                if isinstance(current, dict):
                    current["last_post"] = nowTs
                    current["user_id"] = authorId
                    current["username"] = authorName

            await update_yaml(Config.CONFIG_PATH, _record_post)

        await interaction.followup.send("— Сообщение отправлено в эфир!", ephemeral=True)


class RadioControlView(disnake.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @disnake.ui.button(label="Выйти в эфир", style=disnake.ButtonStyle.gray, emoji="📢", custom_id="radio_send_button")
    async def triggerBroadcastModal(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        appConfig = await loadRadioConfig()
        radiosDict = appConfig.get("radios", {})

        _, radioEntry = findRadioStationUser(interaction.author, radiosDict)
        if not radioEntry or not radioEntry.get("settlement"):
            await interaction.response.send_message(
                "— Сигнал потерян. У вас нет зарегистрированной радиостанции.",
                ephemeral=True,
            )
            return

        remainingSeconds = getRemainingCooldownSeconds(radioEntry)
        if remainingSeconds > 0:
            remainingMinutes = max(1, remainingSeconds // 60)
            await interaction.response.send_message(
                f"— Упс... Радиоэфир занят, ваша очередь будет через: {remainingMinutes}м",
                ephemeral=True,
            )
            return

        await interaction.response.send_modal(RadioBroadcastModal())


class RadioCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.isPersistentViewRestored = False

    @commands.slash_command(name="radio", description="Создать сообщение для радио")
    async def spawnRadioPanel(self, ctx: disnake.ApplicationCommandInteraction):
        if not ctx.author.guild_permissions.administrator:
            await ctx.response.send_message("У вас нет прав администратора.", ephemeral=True)
            return

        await ctx.response.defer(ephemeral=True)

        panelEmbed = disnake.Embed(
            title="Радио",
            description="Нажмите на кнопку чтобы написать новость в эфир",
            color=0x4F3D74,
        )

        radioBannerPath = Config.ASSETS_PATH / "RADIO.png"
        panelFile = None
        if radioBannerPath.exists():
            panelFile = disnake.File(str(radioBannerPath), filename="RADIO.png")
            panelEmbed.set_image(url="attachment://RADIO.png")

        panelView = RadioControlView()
        if panelFile is not None:
            panelMessage = await ctx.channel.send(file=panelFile, embed=panelEmbed, view=panelView)
        else:
            panelMessage = await ctx.channel.send(embed=panelEmbed, view=panelView)

        try:
            Config.MESSAGE_ID_PATH.parent.mkdir(parents=True, exist_ok=True)
            Config.MESSAGE_ID_PATH.write_text(str(panelMessage.id), encoding="utf-8")
            await ctx.followup.send("Панель радио успешно создана и сохранена.", ephemeral=True)
        except Exception as ex:
            logger.error("Ошибка сохранения ID сообщения радио: %s", ex)
            await ctx.followup.send("Панель отправлена, но возникла ошибка сохранения ID.", ephemeral=True)

    @commands.slash_command(name="addradio", description="Добавить или обновить радиостанцию в конфиге")
    async def addRadioStation(
        self,
        ctx: disnake.ApplicationCommandInteraction,
        user: disnake.User = commands.Param(description="Владелец радиостанции"),
        settlement: str = commands.Param(description="Название поселения"),
        embedColor: str = commands.Param(name="embed_col", description="HEX цвет, например #4F3D74"),
        flagUrl: str = commands.Param(default=None, name="flag_url", description="Ссылка на аватар/флаг"),
    ):
        if not ctx.author.guild_permissions.administrator:
            await ctx.response.send_message("У вас нет прав администратора.", ephemeral=True)
            return

        if flagUrl and not isValidHttpUrl(flagUrl):
            await ctx.response.send_message("Некорректный URL флага (используйте http:// или https://).", ephemeral=True)
            return

        def _upsert_station(appConfig: dict) -> int:
            radiosDict = appConfig.setdefault("radios", {})
            existingKey, existingData = findRadioStationUser(user, radiosDict)

            existingStationIds = [
                int(stationData.get("id", 0))
                for stationData in radiosDict.values()
                if isinstance(stationData, dict) and stationData.get("id")
            ]
            nextStationId = (max(existingStationIds) + 1) if existingStationIds else 1

            stationData = dict(existingData) if isinstance(existingData, dict) else {}
            if existingKey and existingKey != str(user.id):
                radiosDict.pop(existingKey, None)

            stationId = stationData.get("id") or nextStationId
            stationData.update({
                "user_id": user.id,
                "username": user.name,
                "settlement": settlement,
                "embed_col": embedColor,
                "flag_url": flagUrl,
                "id": stationId,
            })
            radiosDict[str(user.id)] = stationData
            return int(stationId)

        savedId = await update_yaml(Config.CONFIG_PATH, _upsert_station)
        await ctx.response.send_message(
            f"Радиостанция для {user.mention} (`{user.name}`) успешно сохранена (ID: {savedId}).",
            ephemeral=True,
        )

    @commands.slash_command(name="deleteradio", description="Удалить радиостанцию из конфига")
    async def deleteRadioStation(
        self,
        ctx: disnake.ApplicationCommandInteraction,
        user: disnake.User = commands.Param(description="Владелец радиостанции"),
    ):
        if not ctx.author.guild_permissions.administrator:
            await ctx.response.send_message("У вас нет прав администратора.", ephemeral=True)
            return

        def _remove_station(appConfig: dict) -> bool:
            radiosDict = appConfig.get("radios", {})
            stationKey, _ = findRadioStationUser(user, radiosDict)
            if stationKey and stationKey in radiosDict:
                del radiosDict[stationKey]
                return True
            return False

        removed = await update_yaml(Config.CONFIG_PATH, _remove_station)
        if removed:
            await ctx.response.send_message(f"Радиостанция пользователя `{user.name}` удалена.", ephemeral=True)
        else:
            await ctx.response.send_message("Радиостанция для этого пользователя не найдена.", ephemeral=True)

    @commands.slash_command(name="listradio", description="Показать текущий конфиг радио")
    async def showConfig(self, ctx: disnake.ApplicationCommandInteraction):
        if not ctx.author.guild_permissions.administrator:
            await ctx.response.send_message("У вас нет прав администратора.", ephemeral=True)
            return

        appConfig = await loadRadioConfig()
        if appConfig.get("webhook_url"):
            appConfig["webhook_url"] = "[СКРЫТО]"
        yamlFormattedText = yaml.dump(appConfig, default_flow_style=False, allow_unicode=True)
        if len(yamlFormattedText) > 1900:
            yamlFormattedText = yamlFormattedText[:1900] + "\n..."
        await ctx.response.send_message(f"```yaml\n{yamlFormattedText}\n```", ephemeral=True)

    @commands.Cog.listener()
    async def on_connect(self):
        if self.isPersistentViewRestored:
            return
        self.bot.add_view(RadioControlView())
        self.isPersistentViewRestored = True


def setup(bot: commands.Bot):
    bot.add_cog(RadioCog(bot))
    logger.info("Модуль Radio загружен")
