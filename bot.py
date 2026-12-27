import asyncio
import json
import logging
import re
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlparse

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
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}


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


def youtube_video_id(url: str) -> str | None:
    u = urlparse(url)
    host = (u.netloc or "").lower()
    if "youtu.be" in host:
        return (u.path or "").strip("/").split("/")[0] or None
    if "youtube.com" in host:
        qs = parse_qs(u.query or "")
        if qs.get("v"):
            return qs["v"][0]
        parts = [p for p in (u.path or "").split("/") if p]
        if len(parts) >= 2 and parts[0] in {"shorts", "live", "embed"}:
            return parts[1]
    return None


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
    if description and description.strip() and description.strip() != title:
        d = description.strip()
        if len(d) > 450:
            d = d[:450] + "…"
        parts.append(d)
    parts.append(link)
    text = "\n\n".join(parts)
    return text if len(text) <= limit else text[: limit - 1] + "…"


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
        return 127, "", f"not found: {args[0]}"
    except asyncio.TimeoutError:
        return 124, "", "timeout"


async def yt_dlp(args: list[str], timeout: int = 180) -> tuple[int, str, str]:
    return await run_cmd([sys.executable, "-m", "yt_dlp", *args], timeout=timeout)


async def gallery_dl(args: list[str], timeout: int = 180) -> tuple[int, str, str]:
    return await run_cmd([sys.executable, "-m", "gallery_dl", *args], timeout=timeout)


def http_get_bytes(url: str, timeout: int = 60) -> bytes | None:
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; media-share-bot/1.0)"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except Exception as exc:
        logger.warning("http get failed: %s", exc)
        return None


def http_download(url: str, dest: Path, min_size: int = 2000) -> bool:
    data = http_get_bytes(url, timeout=120)
    if not data or len(data) < min_size:
        return False
    dest.write_bytes(data)
    return True


def collect_media(directory: Path) -> tuple[list[Path], list[Path]]:
    videos, images = [], []
    for p in sorted(directory.rglob("*")):
        if not p.is_file() or p.stat().st_size < 1000:
            continue
        ext = p.suffix.lower()
        if ext in VIDEO_EXT:
            videos.append(p)
        elif ext in IMAGE_EXT:
            images.append(p)
    return videos, images


def looks_like_mp4(path: Path) -> bool:
    try:
        head = path.read_bytes()[:64]
        return b"ftyp" in head
    except Exception:
        return False


# ---------- YouTube ----------
async def publish_youtube(bot: Bot, link: str, user_note: str, status: Message) -> None:
    title, desc = "ویدیو یوتیوب", ""
    code, out, err = await yt_dlp(["-J", "--no-playlist", "--no-warnings", link], timeout=90)
    if code == 0:
        try:
            info = json.loads(out)
            title = str(info.get("title") or title).strip()
            desc = str(info.get("description") or "").strip()
        except json.JSONDecodeError:
            logger.warning("yt-dlp JSON parse failed")
    else:
        logger.warning("yt-dlp -J failed: %s", err[-400:])

    caption = build_caption(title, desc, link, user_note)
    vid = youtube_video_id(link)

    with tempfile.TemporaryDirectory(prefix="yt_") as tmp:
        tmpdir = Path(tmp)
        thumb: Path | None = None
        if vid:
            dest = tmpdir / "thumb.jpg"
            for name in (
                "maxresdefault.jpg",
                "sddefault.jpg",
                "hqdefault.jpg",
                "mqdefault.jpg",
            ):
                url = f"https://i.ytimg.com/vi/{vid}/{name}"
                if await asyncio.to_thread(http_download, url, dest, 5000):
                    thumb = dest
                    break

        if thumb:
            await bot.send_photo(
                settings.content_channel_id,
                photo=FSInputFile(str(thumb)),
                caption=caption,
            )
            await status.edit_text("✅ یوتیوب: تامبنیل + عنوان + لینک")
        else:
            await bot.send_message(
                settings.content_channel_id,
                caption,
                disable_web_page_preview=False,
            )
            await status.edit_text("⚠️ تامبنیل نشد؛ متن + لینک ارسال شد")


# ---------- X / Twitter ----------
async def publish_x(bot: Bot, link: str, user_note: str, status: Message) -> None:
    caption_text = ""
    code_i, out_i, _ = await yt_dlp(["-J", "--no-playlist", "--no-warnings", link], timeout=60)
    if code_i == 0:
        try:
            info = json.loads(out_i)
            caption_text = str(info.get("description") or info.get("title") or "").strip()
        except json.JSONDecodeError:
            pass
    caption = build_caption("", caption_text, link, user_note)

    with tempfile.TemporaryDirectory(prefix="x_") as tmp:
        tmpdir = Path(tmp)

        await yt_dlp(
            [
                "--no-playlist",
                "-f",
                "b",
                "--merge-output-format",
                "mp4",
                "-o",
                str(tmpdir / "v.%(ext)s"),
                link,
            ],
            timeout=180,
        )
        videos, _ = collect_media(tmpdir)
        videos = [v for v in videos if v.stat().st_size > 20_000]

        if videos:
            v = max(videos, key=lambda p: p.stat().st_size)
            await bot.send_video(
                settings.content_channel_id,
                video=FSInputFile(str(v)),
                caption=caption,
                supports_streaming=True,
            )
            await status.edit_text("✅ ایکس: ویدیو ارسال شد")
            return

        img_dir = tmpdir / "img"
        img_dir.mkdir()
        code, out, err = await gallery_dl(
            [
                "--dest",
                str(img_dir),
                "--filename",
                "{id}_{num}.{extension}",
                "-o",
                "extractor.twitter.videos=false",
                link,
            ],
            timeout=120,
        )
        _, images = collect_media(img_dir)
        images = [i for i in images if i.stat().st_size > 12_000]

        if not images:
            await bot.send_message(
                settings.content_channel_id,
                caption,
                disable_web_page_preview=False,
            )
            await status.edit_text(
                f"⚠️ ایکس: ویدیو/عکس مناسب نبود\n<code>{(err or out)[-220:]}</code>",
                parse_mode="HTML",
            )
            return

        first = True
        for img in images[:8]:
            await bot.send_photo(
                settings.content_channel_id,
                photo=FSInputFile(str(img)),
                caption=caption if first else None,
            )
            first = False
        await status.edit_text("✅ ایکس: عکس ارسال شد")


# ---------- Instagram via Cobalt (no IG session) ----------
def cobalt_resolve(url: str) -> dict:
    endpoint = f"{settings.cobalt_api}/"
    body = json.dumps({"url": url}).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "media-share-bot/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="ignore")
        try:
            return json.loads(raw)
        except Exception:
            raise RuntimeError(f"Cobalt HTTP {e.code}: {raw[:300]}") from e


def cobalt_media_urls(data: dict) -> list[str]:
    urls: list[str] = []
    status = data.get("status")
    if status in {"tunnel", "redirect", "stream"} and data.get("url"):
        urls.append(str(data["url"]))
    elif status == "picker":
        for item in data.get("picker") or []:
            u = item.get("url")
            if u:
                urls.append(str(u))
    elif data.get("url"):
        urls.append(str(data["url"]))
    # بعضی instanceها local-processing
    if not urls and data.get("tunnel"):
        urls.append(str(data["tunnel"]))
    return urls


async def publish_instagram(bot: Bot, link: str, user_note: str, status: Message) -> None:
    # Cobalt معمولاً کپشن اینستا نمی‌دهد
    caption = build_caption("", "", link, user_note)

    try:
        data = await asyncio.to_thread(cobalt_resolve, link)
    except Exception as exc:
        logger.exception("cobalt failed")
        await bot.send_message(
            settings.content_channel_id,
            caption,
            disable_web_page_preview=False,
        )
        await status.edit_text(
            f"⚠️ Cobalt در دسترس نبود\n<code>{exc}</code>",
            parse_mode="HTML",
        )
        return

    urls = cobalt_media_urls(data)
    if not urls:
        await bot.send_message(
            settings.content_channel_id,
            caption,
            disable_web_page_preview=False,
        )
        await status.edit_text(
            f"⚠️ مدیا از Cobalt نیامد\n<code>{json.dumps(data, ensure_ascii=False)[:280]}</code>",
            parse_mode="HTML",
        )
        return

    with tempfile.TemporaryDirectory(prefix="ig_") as tmp:
        tmpdir = Path(tmp)
        sent = 0
        for i, file_url in enumerate(urls[:10]):
            lower = file_url.lower()
            ext = ".mp4" if any(x in lower for x in ("mp4", "video", "mov")) else ".jpg"
            path = tmpdir / f"m{i}{ext}"
            ok = await asyncio.to_thread(http_download, file_url, path, 1000)
            if not ok:
                continue

            is_video = path.suffix.lower() in VIDEO_EXT or looks_like_mp4(path)
            if is_video and path.suffix.lower() not in VIDEO_EXT:
                path = path.rename(path.with_suffix(".mp4"))

            cap = caption if sent == 0 else None
            if is_video:
                await bot.send_video(
                    settings.content_channel_id,
                    video=FSInputFile(str(path)),
                    caption=cap,
                    supports_streaming=True,
                )
            else:
                await bot.send_photo(
                    settings.content_channel_id,
                    photo=FSInputFile(str(path)),
                    caption=cap,
                )
            sent += 1

        if sent == 0:
            await bot.send_message(
                settings.content_channel_id,
                caption,
                disable_web_page_preview=False,
            )
            await status.edit_text("⚠️ دانلود فایل از URL برگشتی Cobalt fail شد")
            return

    await status.edit_text("✅ اینستاگرام (بدون سشن) ارسال شد")


dp = Dispatcher()


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        await message.answer("دسترسی مجاز نیست.")
        return
    await message.answer(
        "لینک را بفرست:\n\n"
        "• یوتیوب → تامبنیل + عنوان + لینک\n"
        "• ایکس → ویدیو یا عکس + متن\n"
        "• اینستا → عکس/ویدیو (بدون سشن اینستا، از طریق Cobalt)\n\n"
        "توضیح اختیاری را بالای لینک بنویس."
    )


@dp.message(F.chat.type == "private", F.text)
async def on_text(message: Message, bot: Bot) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    if not message.text:
        return

    parsed = extract_link(message.text)
    if not parsed:
        await message.answer("لینک اینستا / ایکس / یوتیوب پیدا نشد.")
        return

    link, platform = parsed
    note = message.text.replace(link, "").strip()
    status = await message.answer("⏳ در حال آماده‌سازی…")

    try:
        if platform == "yt":
            await publish_youtube(bot, link, note, status)
        elif platform == "x":
            await publish_x(bot, link, note, status)
        else:
            await publish_instagram(bot, link, note, status)
    except Exception as exc:
        logger.exception("publish failed")
        await status.edit_text(f"❌ خطا: {exc}")


async def main() -> None:
    bot = Bot(token=settings.bot_token)
    await bot.delete_webhook(drop_pending_updates=True)
    logger.info("media-share-bot started (cobalt=%s)", settings.cobalt_api)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())