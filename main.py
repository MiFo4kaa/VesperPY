import logging
import disnake
from disnake.ext import commands

from core.config import BASE_DIR, load_main_config
from core.database import Database
from core.http import HttpClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("vesper.main")


class VesperBot(commands.Bot):
    async def close(self) -> None:
        await HttpClient.close()
        await Database.close(force=True)
        await super().close()


intents = disnake.Intents.default()
intents.members = True
intents.message_content = True

allowed_mentions = disnake.AllowedMentions(
    everyone=False,
    roles=False,
    users=True,
)

bot = VesperBot(
    command_prefix="!",
    intents=intents,
    allowed_mentions=allowed_mentions,
)

main_config = load_main_config()
bot_token = main_config.get("bot_token")

cogs_dir = BASE_DIR / "cogs"
for cog_file in sorted(cogs_dir.glob("*.py")):
    if cog_file.name.startswith("_"):
        continue
    extension_name = f"cogs.{cog_file.stem}"
    try:
        bot.load_extension(extension_name)
    except Exception:
        logger.exception("Не удалось загрузить расширение %s", extension_name)

if __name__ == "__main__":
    bot.run(bot_token)
