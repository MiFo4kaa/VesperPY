from collections import OrderedDict, deque
import logging
from pathlib import Path
import re

import disnake
from disnake.ext import commands
from openai import AsyncOpenAI

from core.config import load_main_config, parse_id_set, resolve_path

logger = logging.getLogger("vesper.ai_chat")

mainConfig = load_main_config()
cogConfig = mainConfig.get("chating", {})


class Config:
    OPENROUTER_API_KEY = cogConfig.get("api_key", "")
    OPENROUTER_BASE_URL = cogConfig.get("base_url", "https://openrouter.ai/api/v1")
    MODEL_NAME = cogConfig.get("model_name", "minimax/minimax-m3:free")
    MEMORY_LIMIT = int(cogConfig.get("memory_limit", 5))
    MAX_TRACKED_SESSIONS = int(cogConfig.get("max_tracked_sessions", 500))
    SYSTEM_PROMPT_PATH = resolve_path(cogConfig.get("system_prompt_path", "prompts/system_prompt.txt"))
    DISABLED_CHANNEL_IDS: set[int] = parse_id_set(cogConfig.get("disabled_channels", []))


def loadSystemPrompt(filePath: Path) -> str:
    try:
        if filePath.exists():
            return filePath.read_text(encoding="utf-8").strip()
    except Exception as readError:
        logger.error("Ошибка чтения системного промпта: %s", readError)
    return ""


class Chating(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.apiClient = AsyncOpenAI(
            api_key=Config.OPENROUTER_API_KEY,
            base_url=Config.OPENROUTER_BASE_URL,
            timeout=30.0,
        )
        self.systemPrompt = loadSystemPrompt(Config.SYSTEM_PROMPT_PATH)
        self.userMemoryMap: OrderedDict[str | int, deque[dict[str, str]]] = OrderedDict()

    def cog_unload(self):
        self.userMemoryMap.clear()

    def extractUserPrompt(self, messageContent: str, botId: int) -> str | None:
        mentionPatterns = (f"<@{botId}>", f"<@!{botId}>")
        for mention in mentionPatterns:
            if messageContent.startswith(mention):
                return messageContent[len(mention):].strip()

        nameMatch = re.match(r"^\s*веспер\b[\s,.:!?-]*(.*)$", messageContent, flags=re.IGNORECASE | re.DOTALL)
        if nameMatch:
            return nameMatch.group(1).strip()

        return None

    async def checkIsReplyToBot(self, message: disnake.Message, botId: int) -> bool:
        if not message.reference or not message.reference.message_id:
            return False
        if message.author.id == botId:
            return False

        resolved = message.reference.resolved
        if isinstance(resolved, disnake.Message):
            return resolved.author.id == botId
        if resolved is not None:
            return False

        cachedMessage = self.bot.get_message(message.reference.message_id)
        if cachedMessage is not None:
            return cachedMessage.author.id == botId

        try:
            referencedMessage = await message.channel.fetch_message(message.reference.message_id)
            return referencedMessage.author.id == botId
        except Exception:
            return False

    def _getSessionMemory(self, sessionIdentifier: str | int) -> deque[dict[str, str]]:
        if sessionIdentifier in self.userMemoryMap:
            self.userMemoryMap.move_to_end(sessionIdentifier)
            return self.userMemoryMap[sessionIdentifier]

        while len(self.userMemoryMap) >= Config.MAX_TRACKED_SESSIONS:
            self.userMemoryMap.popitem(last=False)

        memoryQueue: deque[dict[str, str]] = deque(maxlen=Config.MEMORY_LIMIT)
        self.userMemoryMap[sessionIdentifier] = memoryQueue
        return memoryQueue

    async def generateAiResponse(self, messageHistory: list[dict[str, str]]) -> str:
        apiResponse = await self.apiClient.chat.completions.create(
            model=Config.MODEL_NAME,
            messages=messageHistory,
        )

        try:
            generatedText = (apiResponse.choices[0].message.content or "").strip()
        except Exception:
            generatedText = ""

        return generatedText or "Извините, я не смог ничего сгенерировать."

    @commands.Cog.listener()
    async def on_message(self, message: disnake.Message):
        if not message.guild or message.channel.id in Config.DISABLED_CHANNEL_IDS:
            return

        botUser = getattr(self.bot, "user", None)
        rawContent = (message.content or "").strip()
        if not botUser or not rawContent:
            return

        if message.author.bot and not message.webhook_id:
            return

        extractedPrompt = self.extractUserPrompt(rawContent, botUser.id)

        if not extractedPrompt and await self.checkIsReplyToBot(message, botUser.id):
            extractedPrompt = rawContent

        if not extractedPrompt:
            return

        if message.webhook_id:
            sessionIdentifier: str | int = f"webhook_{message.webhook_id}_{message.author.display_name}"
        else:
            sessionIdentifier = message.author.id

        activeUserMemory = self._getSessionMemory(sessionIdentifier)
        activeUserMemory.append({"role": "user", "content": extractedPrompt[:2000]})

        conversationPayload: list[dict[str, str]] = []
        if self.systemPrompt:
            conversationPayload.append({"role": "system", "content": self.systemPrompt})
        conversationPayload.extend(list(activeUserMemory))

        try:
            async with message.channel.typing():
                assistantReply = await self.generateAiResponse(conversationPayload)
                trimmedReply = assistantReply[:2000]
                activeUserMemory.append({"role": "assistant", "content": trimmedReply})
                await message.reply(
                    trimmedReply,
                    mention_author=False,
                    allowed_mentions=disnake.AllowedMentions.none(),
                )
        except Exception as executionError:
            logger.error("Ошибка обращения к ИИ: %s", executionError)
            await message.reply(
                "Произошла ошибка при обращении к ИИ.",
                mention_author=False,
                allowed_mentions=disnake.AllowedMentions.none(),
            )


def setup(bot: commands.Bot):
    bot.add_cog(Chating(bot))
    logger.info("Модуль AiChating загружен")
