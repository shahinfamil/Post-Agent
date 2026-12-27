import asyncio
import json
import logging
import re
import sys
import tempfile
import urllib.request
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import FSInputFile, Message

from config import load_settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("media-share-bot")
settings = load_settings()

RE_X = re.compile(r"https?://(?:www\.)?(?:twitter\.com|x\.com)/[^\s]+", re.I)
RE_IG = re.compile(r"https?://(?:www\.)?instagram\.com/[^\s]+", re.I)
RE_YT = re.compile(
    r"https?://(?:www\.)?(?:youtube\.com/(?:watch\?v=|shorts/|live/)|youtu\.be/)[^\s]+",
    re.I,
)

VIDEO_EXT = {".mp4", ".webm", ".mkv", ".mov", ".m4v"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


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


async def run_cmd(args: list[str], timeout: int = 180) -> tuple[int, str, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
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
        return 127, "", f"command not found: {args[0]}"
    except asyncio.TimeoutError:
        return 124, "", "timeout"


async def yt_dlp(args: list[str], timeout: int = 180) -> tuple[int, str, str]:
    return await run_cmd([sys.executable, "-m", "yt_dlp", *args], timeout=timeout)


async def gallery_dl(args: list[str], timeout: int = 180) -> tuple[int, str, str]:
    # gallery-dl بعد از pip معمولاً به‌صورت ماژول هم قابل اجرا است
    return await run_cmd(
        [sys.executable, "-m", "gallery_dl", *args],
        timeout=timeout,
    )


def build_caption(
    title: str,
    description: str,
    link: str,
    user_note: str,
    limit: int = 1000,
) -> str:
    parts: list[str] = []
    if user_note:
        parts.append(user_note)
    if title:
        parts.append(title)
    if description and description != title:
        d = description.strip()
        if len(d) > 500:
            d = d[:500] + "…"
        parts.append(d)
    parts.append(link)
    text = "\n\n".join(parts)
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---------- یوتیوب: فقط متادیتا + تامبنیل ----------
async def publish_youtube(bot: Bot, link: str, user_note: str, status: Message) -> None:
    with tempfile.TemporaryDirectory(prefix="yt_") as tmp:
        tmpdir = Path(tmp)

        # متادیتا
        code, out, err = await yt_dlp(["-J", "--no-playlist", link], timeout=90)
        info = None
        if code == 0:
            try:
                info = json.loads(out)
            except json.JSONDecodeError:
                info = None
        else:
            logger.warning("yt info failed: %s", err[-500:])

        title = str((info or {}).get("title") or "ویدیو یوتیوب").strip()
        desc = str((info or {}).get("description") or "").strip()
        caption = build_caption(title, desc, link, user_note)

        # تامبنیل با خود yt-dlp (قابل‌اعتمادتر از urllib تنها)
        thumb_file: Path | None = None
        code2, _, err2 = await yt_dlp(
            [
                "--no-playlist",
                "--skip-download",
                "--write-thumbnail",
                "--convert-thumbnails",
                "jpg",
                "-o",
                str(tmpdir / "thumb"),
                link,
            ],
            timeout=90,
        )
        if code2 != 0:
            logger.warning("yt thumb yt-dlp failed: %s", err2[-400:])

        candidates = list(tmpdir.glob("thumb*")) + list(tmpdir.glob("*.jpg"))
        candidates = [p for p in candidates if p.is_file() and p.stat().st_size > 0]
        if candidates:
            thumb_file = candidates[0]
        else:
            # fallback: URL داخل JSON
            thumb_url = (info or {}).get("thumbnail")
            if not thumb_url:
                thumbs = (info or {}).get("thumbnails") or []
                if thumbs:
                    thumb_url = thumbs[-1].get("url")
            if thumb_url:
                dest = tmpdir / "thumb_dl.jpg"
                try:
                    urllib.request.urlretrieve(str(thumb_url), str(dest))
                    if dest.exists() and dest.stat().st_size > 0:
                        thumb_file = dest
                except Exception as exc:
                    logger.warning("urllib thumb failed: %s", exc)

        if thumb_file:
            await bot.send_photo(
                settings.content_channel_id,
                photo=FSInputFile(str(thumb_file)),
                caption=caption,
            )
            await status.edit_text("✅ یوتیوب: تامبنیل + عنوان + لینک ارسال شد.")
        else:
            await bot.send_message(
                settings.content_channel_id,
                caption,
                disable_web_page_preview=False,
            )
            await status.edit_text(
                "⚠️ تامبنیل گرفته نشد؛ عنوان/لینک با preview ارسال شد.\n"
                "روی سرور چک کن: python -m yt_dlp -J <url>"
            )


# ---------- اینستا / ایکس: gallery-dl ----------
async def publish_ig_or_x(bot: Bot, link: str, user_note: str, status: Message) -> None:
    with tempfile.TemporaryDirectory(prefix="gx_") as tmp:
        tmpdir = Path(tmp)

        code, out, err = await gallery_dl(
            [
                "--dest", str(tmpdir),
                "--filename", "{id}_{num}.{extension}",
                "--write-metadata",
                link,
            ],
            timeout=180,
        )
        if code != 0:
            logger.warning("gallery-dl failed: %s", err[-800:] or out[-400:])

        files = [
            p
            for p in sorted(tmpdir.rglob("*"))
            if p.is_file() and p.suffix.lower() in VIDEO_EXT | IMAGE_EXT
        ]
        # متادیتا اختیاری برای کپشن
        title = ""
        desc = ""
        meta_files = list(tmpdir.rglob("*.json"))
        if meta_files:
            try:
                meta = json.loads(meta_files[0].read_text(encoding="utf-8", errors="ignore"))
                desc = str(
                    meta.get("description")
                    or meta.get("content")
                    or meta.get("title")
                    or ""
                ).strip()
            except Exception:
                pass

        caption = build_caption(title, desc, link, user_note)

        if not files:
            await bot.send_message(
                settings.content_channel_id,
                caption,
                disable_web_page_preview=False,
            )
            hint = (err or out or "")[-250:]
            await status.edit_text(
                f"⚠️ فایل مدیا نیامد؛ فقط متن/لینک.\n<code>{hint}</code>",
                parse_mode="HTML",
            )
            return

        first = True
        for f in files[:10]:
            cap = caption if first else None
            first = False
            if f.suffix.lower() in VIDEO_EXT:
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

        await status.edit_text("✅ مدیا + کپشن در کانال منتشر شد.")


dp = Dispatcher()


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        await message.answer("دسترسی مجاز نیست.")
        return
    await message.answer(
        "لینک بفرست:\n"
        "• اینستا / ایکس → gallery-dl (عکس/ویدیو + کپشن)\n"
        "• یوتیوب → yt-dlp (تامبنیل + عنوان + لینک)"
    )


@dp.message(F.chat.type == "private", F.text)
async def on_private_text(message: Message, bot: Bot) -> None:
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
    status = await message.answer("⏳ در حال آماده‌سازی…")

    try:
        if platform == "yt":
            await publish_youtube(bot, link, user_note, status)
        else:
            await publish_ig_or_x(bot, link, user_note, status)
    except Exception as exc:
        logger.exception("publish failed")
        await status.edit_text(f"❌ خطا: {exc}")


async def main() -> None:
    bot = Bot(token=settings.bot_token)
    await bot.delete_webhook(drop_pending_updates=True)
    logger.info("media-share-bot started")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())