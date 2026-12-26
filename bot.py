import asyncio
import json
import logging
import re
import tempfile
import urllib.request
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import FSInputFile, Message

from config import load_settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("media-share-bot")

settings = load_settings()

RE_X = re.compile(r"https?://(?:www\.)?(?:twitter\.com|x\.com)/[^\s]+", re.I)
RE_IG = re.compile(r"https?://(?:www\.)?instagram\.com/[^\s]+", re.I)
RE_YT = re.compile(
    r"https?://(?:www\.)?(?:youtube\.com/(?:watch\?v=|shorts/|live/)|youtu\.be/)[^\s]+",
    re.I,
)


def extract_link(text: str) -> tuple[str, str] | None:
    if not text:
        return None
    for regex, name in ((RE_IG, "ig"), (RE_X, "x"), (RE_YT, "yt")):
        m = regex.search(text)
        if m:
            return m.group(0).rstrip(").,]>'\"\\"), name
    return None


def is_owner(user_id: int) -> bool:
    if not settings.owner_ids:
        return True
    return user_id in settings.owner_ids


async def run_yt_dlp(args: list[str], timeout: int = 180) -> tuple[int, str, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            "yt-dlp",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return (
            proc.returncode or 0,
            out.decode(errors="ignore"),
            err.decode(errors="ignore"),
        )
    except FileNotFoundError:
        return 127, "", "yt-dlp not found in PATH"
    except asyncio.TimeoutError:
        return 124, "", "timeout"


async def fetch_info(url: str) -> dict | None:
    code, out, err = await run_yt_dlp(["-J", "--no-playlist", url], timeout=90)
    if code != 0:
        logger.warning("info failed: %s", err[-500:])
        return None
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return None


async def download_media(url: str, directory: Path) -> list[Path]:
    out_tmpl = str(directory / "%(id)s_%(autonumber)s.%(ext)s")
    code, _, err = await run_yt_dlp(
        [
            "--no-playlist",
            "-f",
            "bv*[filesize<45M]+ba/b[filesize<45M]/b/best",
            "--merge-output-format",
            "mp4",
            "-o",
            out_tmpl,
            url,
        ],
        timeout=180,
    )
    if code != 0:
        logger.warning("download failed: %s", err[-500:])
    return [p for p in sorted(directory.glob("*")) if p.is_file() and p.stat().st_size > 0]


def download_thumb_url(url: str, dest: Path) -> Path | None:
    try:
        urllib.request.urlretrieve(url, str(dest))
        return dest if dest.exists() and dest.stat().st_size > 0 else None
    except Exception as exc:
        logger.warning("thumb failed: %s", exc)
        return None


def build_caption(info: dict | None, link: str, user_note: str, limit: int = 1000) -> str:
    title = ""
    desc = ""
    if info:
        title = str(info.get("title") or "").strip()
        desc = str(info.get("description") or "").strip()
    parts: list[str] = []
    if user_note:
        parts.append(user_note)
    if title:
        parts.append(title)
    if desc and desc != title:
        if len(desc) > 500:
            desc = desc[:500] + "…"
        parts.append(desc)
    parts.append(link)
    text = "\n\n".join(parts)
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def publish_youtube(bot: Bot, link: str, user_note: str, status: Message) -> None:
    info = await fetch_info(link)
    caption = build_caption(info, link, user_note)
    thumb_path: Path | None = None

    with tempfile.TemporaryDirectory(prefix="yt_") as tmp:
        tmpdir = Path(tmp)
        thumb_url = None
        if info:
            thumb_url = info.get("thumbnail")
            if not thumb_url:
                thumbs = info.get("thumbnails") or []
                if thumbs:
                    thumb_url = thumbs[-1].get("url")
        if thumb_url:
            thumb_path = download_thumb_url(thumb_url, tmpdir / "thumb.jpg")

        if thumb_path:
            await bot.send_photo(
                settings.content_channel_id,
                photo=FSInputFile(str(thumb_path)),
                caption=caption,
            )
        else:
            await bot.send_message(
                settings.content_channel_id,
                caption,
                disable_web_page_preview=False,
            )
    await status.edit_text("یوتیوب → کانال (تامبنیل + لینک).")


async def publish_ig_or_x(bot: Bot, link: str, user_note: str, status: Message) -> None:
    info = await fetch_info(link)
    caption = build_caption(info, link, user_note)

    with tempfile.TemporaryDirectory(prefix="media_") as tmp:
        tmpdir = Path(tmp)
        files = await download_media(link, tmpdir)

        if not files:
            await bot.send_message(
                settings.content_channel_id,
                caption,
                disable_web_page_preview=False,
            )
            await status.edit_text("مدیا گرفته نشد؛ فقط متن/لینک ارسال شد.")
            return

        first = True
        for f in files[:10]:
            cap = caption if first else None
            first = False
            ext = f.suffix.lower()
            if ext in {".mp4", ".webm", ".mkv", ".mov"}:
                await bot.send_video(
                    settings.content_channel_id,
                    video=FSInputFile(str(f)),
                    caption=cap,
                    supports_streaming=True,
                )
            else:
                await bot.send_photo(
                    settings.content_channel_id,
                    photo=FSInputFile(str(f)),
                    caption=cap,
                )
    await status.edit_text("مدیا + کپشن در کانال منتشر شد.")


dp = Dispatcher()


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        await message.answer("دسترسی نداری.")
        return
    await message.answer(
        "لینک اینستاگرام، ایکس یا یوتیوب را بفرست.\n"
        "• اینستا / ایکس → عکس یا ویدیو + کپشن در کانال\n"
        "• یوتیوب → تامبنیل + عنوان + لینک در کانال"
    )


@dp.message(F.chat.type == "private", F.text)
async def on_link(message: Message, bot: Bot) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    if not message.text:
        return

    parsed = extract_link(message.text)
    if not parsed:
        await message.answer("لینک اینستا، ایکس یا یوتیوب پیدا نشد.")
        return

    link, platform = parsed
    user_note = message.text.replace(link, "").strip()
    status = await message.answer("در حال آماده‌سازی…")

    try:
        if platform == "yt":
            await publish_youtube(bot, link, user_note, status)
        else:
            await publish_ig_or_x(bot, link, user_note, status)
    except Exception as exc:
        logger.exception("publish failed")
        await status.edit_text(f"خطا: {exc}")


async def main() -> None:
    bot = Bot(token=settings.bot_token)
    await bot.delete_webhook(drop_pending_updates=True)
    logger.info("media-share-bot starting")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())