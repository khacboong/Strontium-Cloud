"""Smaller versions of a video, made while someone watches it.

A video is offered as HLS: a playlist of short pieces for each quality. ffmpeg makes the pieces when they are
asked for, and a little ahead. They are a cache inside the storage folder that empties itself.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from starlette.concurrency import run_in_threadpool

from .db import new_id
from .files import FREE_SPACE_RESERVE, CloudError, Files

log = logging.getLogger("strontium")
HEIGHTS = (1080, 720, 480, 360, 240)
PIECE = 4  # seconds
AT_ONCE = 15  # pieces that one run of ffmpeg makes
AHEAD = 4  # pieces that should be ready before they are needed
MAX_RUNS = 3
CACHE_LIMIT = 5 * 10**9
# Playlists and similar formats can name other files on this computer, so ffmpeg may only open real video files.
FORMATS = "mov,mp4,matroska,webm,avi,mpegts,mpeg,mpegvideo,flv,ogg,asf,h264,hevc"
SAFE = ["-protocol_whitelist", "file", "-format_whitelist", FORMATS]
EXACT_RATES = {23.98: "24000/1001", 29.97: "30000/1001", 47.95: "48000/1001", 59.94: "60000/1001"}


@dataclass(frozen=True)
class Video:
    duration: float
    width: int  # as it is shown: turned, and with square pixels
    height: int
    rate: float
    sound: bool
    browser: bool  # browsers can play the file as it is

    @property
    def quality(self) -> int:
        """What people call it: 1080 for 1920x1080, but also for 1080x1920 and for a wide 1920x800."""
        return max(min(self.width, self.height), round(max(self.width, self.height) * 9 / 16))

    @property
    def qualities(self) -> list[int]:
        top = min(self.quality, HEIGHTS[0])
        return [top, *(h for h in HEIGHTS if h < top * 0.95)]

    @property
    def pieces(self) -> int:
        return max(1, math.ceil(round(self.duration / PIECE, 3)))

    def size(self, quality: int) -> tuple[int, int]:
        scale = min(1.0, quality / self.quality)
        return max(2, round(self.width * scale / 2) * 2), max(2, round(self.height * scale / 2) * 2)


def bitrate(quality: int) -> int:
    """The most a quality may use, in bits per second. 5 Mbit/s for 1080p."""
    return round(5_000_000 * (max(quality, 144) / 1080) ** 1.5)


@functools.cache
def find_ffmpeg() -> str | None:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError):  # RuntimeError: no program for this kind of computer
        return shutil.which("ffmpeg")


def read_video(text: str) -> Video | None:
    """What ffmpeg says about a file. The bundled ffmpeg comes without ffprobe, which would give this as JSON."""
    length = re.search(r"Duration: (\d+):(\d\d):(\d\d(?:\.\d+)?)", text)
    picture = next((line for line in re.findall(r"Stream #0:\d+.*?: Video: (.*)", text) if "(attached pic)" not in line), None)
    size = re.search(r"[ ,](\d{2,5})x(\d{2,5})(?:[ ,\[]|$)", picture or "")
    if not length or not size:
        return None
    duration = int(length[1]) * 3600 + int(length[2]) * 60 + float(length[3])
    width, height = int(size[1]), int(size[2])
    if duration <= 0:
        return None
    pixel = re.search(r"SAR (\d+):(\d+)", picture)
    if pixel and int(pixel[1]) and int(pixel[2]):
        width = round(width * int(pixel[1]) / int(pixel[2]))
    turned = re.search(r"rotation of (-?[\d.]+) degrees", text)
    if turned and round(abs(float(turned[1])) / 90) % 2:
        width, height = height, width
    rate = re.search(r"([\d.]+)(k?) (?:fps|tbr)", picture)
    rate = float(rate[1]) * (1000 if rate[2] else 1) if rate else 30.0
    sound = re.search(r"Stream #0:\d+.*?: Audio: (\w+)", text)
    codec = picture.split()[0].strip(",")
    plays = codec in ("vp8", "vp9", "av1") or (codec == "h264" and re.search(r"yuvj?420p[(,]", picture) is not None)
    hears = sound is None or sound[1] in ("aac", "mp3", "opus", "vorbis", "flac")
    container = re.search(r"Input #0, ([\w,]+), from", text)
    opens = container is not None and bool({"mp4", "webm"} & set(container[1].split(",")))
    return Video(duration, width, height, rate, sound is not None, plays and hears and opens)


class Run:
    """One run of ffmpeg. It works in its own folder, and complete pieces move to where they are looked for."""

    def __init__(self, folder: Path, key: tuple[str, int], start: int, end: int):
        self.folder, self.key, self.start, self.end = folder, key, start, end
        self.work = folder / f"work-{new_id()}"
        self.next = start  # the piece it is making now
        self.waiting = 0
        self.over = self.failed = False
        self.process: subprocess.Popen | None = None

    def collect(self) -> None:
        while (piece := self.work / f"{self.next}.ts").exists():  # ffmpeg gives it this name when it is complete
            os.replace(piece, self.folder / piece.name)
            self.next += 1

    def follow(self) -> None:
        try:
            while self.process.poll() is None:
                self.collect()
                time.sleep(0.05)
            self.collect()
            self.failed = self.next < self.end
        except OSError as e:
            log.warning("Storing a part of a video failed: %s", e)
            self.stop()
            self.failed = True
        finally:
            self.process.wait()
            shutil.rmtree(self.work, ignore_errors=True)
            self.over = True

    def stop(self) -> None:
        try:
            self.process.kill()
        except OSError:
            pass


class Videos:
    def __init__(self, files: Files):
        self.files, self.folder = files, files.videos
        self.known: dict[str, Video | None] = {}
        self.runs: list[Run] = []
        self.lock = threading.Lock()
        self.closed = False
        for old in self.folder.glob("*/*/work-*"):  # the computer was switched off while ffmpeg worked
            shutil.rmtree(old, ignore_errors=True)

    def close(self) -> None:
        with self.lock:
            self.closed = True
            runs = list(self.runs)
        for run in runs:
            run.stop()

    # ---- what there is ------------------------------------------------------------

    def look(self, sha: str) -> Video:
        ffmpeg = find_ffmpeg()
        if ffmpeg and sha not in self.known:
            command = [ffmpeg, "-hide_banner", "-nostdin", *SAFE, "-i", str(self.files.blob(sha))]
            try:
                done = subprocess.run(command, capture_output=True, timeout=30, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
                self.known[sha] = read_video(done.stderr.decode("utf-8", "replace"))
            except (OSError, subprocess.TimeoutExpired) as e:
                log.warning("Looking at a video failed: %s", e)
        video = self.known.get(sha)
        if video is None:
            raise CloudError(415, "This video can only be played as it is.", "no_video")
        return video

    def describe(self, sha: str) -> dict:
        video = self.look(sha)
        return {"duration": video.duration, "quality": video.quality, "qualities": video.qualities, "browser": video.browser}

    def playlist(self, sha: str, query: str) -> str:
        """All qualities, for players that choose by themselves."""
        video, lines = self.look(sha), ["#EXTM3U", "#EXT-X-VERSION:3"]
        for quality in video.qualities:
            width, height = video.size(quality)
            most = round(bitrate(quality) * 1.1) + 140_000
            lines += [f'#EXT-X-STREAM-INF:BANDWIDTH={most},RESOLUTION={width}x{height},NAME="{quality}p"', f"{quality}.m3u8{query}"]
        return "\n".join(lines) + "\n"

    def pieces(self, sha: str, quality: int, query: str) -> str:
        video = self._offered(sha, quality)
        lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{PIECE + 1}", "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
        for n in range(video.pieces):
            lines += [f"#EXTINF:{max(0.05, min(PIECE, video.duration - n * PIECE)):.3f},", f"{quality}-{n}.ts{query}"]
        return "\n".join([*lines, "#EXT-X-ENDLIST"]) + "\n"

    def _offered(self, sha: str, quality: int) -> Video:
        video = self.look(sha)
        if quality not in video.qualities:
            raise CloudError(404, "This video doesn't have that quality.", "not_found")
        return video

    # ---- making pieces --------------------------------------------------------------

    async def piece(self, sha: str, quality: int, n: int, gone: Callable[[], Awaitable[bool]]) -> Path:
        """Wait until a piece is there. gone tells whether the person has closed the video or jumped elsewhere."""
        video = await run_in_threadpool(self._offered, sha, quality)
        if n >= video.pieces:
            raise CloudError(404, "The video is shorter than that.", "not_found")
        path = self.folder / sha / str(quality) / f"{n}.ts"
        run, tries, turn = None, 0, 0
        try:
            while not path.exists():
                if run and run.over:
                    if path.exists():
                        break
                    tries += run.failed  # it may also have been stopped for someone else
                    if tries > 1:
                        raise CloudError(415, "This video can't be converted.", "no_video")
                    self._leave(run)
                    run = None
                if run is None:
                    run = await run_in_threadpool(self._join, sha, quality, n, video)
                turn += 1
                if turn % 10 == 0 and await gone():
                    raise CloudError(499, "Nobody waits for this part any more.", "gone")
                await asyncio.sleep(0.05)
        finally:
            if run:
                self._leave(run)
        await run_in_threadpool(self._served, path, sha, quality, n, video)
        return path

    def _leave(self, run: Run) -> None:
        with self.lock:
            run.waiting -= 1

    def _join(self, sha: str, quality: int, n: int, video: Video) -> Run | None:
        """A run that makes this piece soon, or a new one. None if all are busy for other people."""
        with self.lock:
            self.runs = [r for r in self.runs if not r.over]
            for run in self.runs:
                if run.key == (sha, quality) and run.start <= n < run.end and n <= run.next + AHEAD:
                    run.waiting += 1
                    return run
            # Whoever watches this video has chosen another quality or place, so what nobody waits for only costs time.
            idle = [r for r in self.runs if not r.waiting]
            for run in idle:
                if run.key[0] == sha or len(self.runs) >= MAX_RUNS:
                    run.stop()
                    self.runs.remove(run)
            if len(self.runs) >= MAX_RUNS:
                return None
            run = self._start(sha, quality, n, video)
            run.waiting += 1
            return run

    def _served(self, path: Path, sha: str, quality: int, n: int, video: Video) -> None:
        try:
            os.utime(path)  # what was watched last is deleted last
        except OSError:
            pass
        with self.lock:
            self.runs = [r for r in self.runs if not r.over]
            for ahead in range(n + 1, min(n + 1 + AHEAD, video.pieces)):
                if (path.parent / f"{ahead}.ts").exists():
                    continue
                busy = any(r.key == (sha, quality) and r.start <= ahead < r.end for r in self.runs)
                if not busy and len(self.runs) < MAX_RUNS:
                    try:
                        self._start(sha, quality, ahead, video)
                    except CloudError:
                        pass  # whoever needs the piece will hear about it
                return

    def _start(self, sha: str, quality: int, n: int, video: Video) -> Run:
        if self.closed:
            raise CloudError(503, "The server is stopping.", "stopping")
        self._make_room()
        folder = self.folder / sha / str(quality)
        end = n + 1
        while end < min(n + AT_ONCE, video.pieces) and not (folder / f"{end}.ts").exists():
            end += 1
        run = Run(folder, (sha, quality), n, end)
        try:
            run.work.mkdir(parents=True)
            command = [find_ffmpeg(), *self._arguments(self.files.blob(sha), run, quality, video)]
            run.process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW
            )
        except OSError as e:
            shutil.rmtree(run.work, ignore_errors=True)
            log.warning("Converting a video failed: %s", e)
            raise CloudError(500, "The server couldn't convert this video.", "no_video") from e
        self.runs.append(run)
        threading.Thread(target=run.follow, daemon=True, name="video").start()
        return run

    @staticmethod
    def _arguments(source: Path, run: Run, quality: int, video: Video) -> list[str]:
        start, length = run.start * PIECE, min(run.end * PIECE, video.duration) - run.start * PIECE
        width, height = video.size(quality)
        most, highest = bitrate(quality), 60 if quality > 480 else 30
        rate = str(highest) if not 1 <= video.rate <= highest else EXACT_RATES.get(video.rate, str(video.rate))
        # A steady rate from exactly 0 cuts all pieces at the same places, wherever a run begins. The last picture
        # and silence fill up the end, because the picture and the sound are often not equally long.
        # Encoded sound begins a moment before 0. One second more for all keeps ffmpeg from moving only the first piece.
        picture = f"scale={width}:{height},setsar=1,fps={rate}:start_time=0,tpad=stop=-1:stop_mode=clone,format=yuv420p"
        sound = ["-map", "0:a:0", "-af", "aresample=48000:async=1:first_pts=0,apad", "-c:a", "aac", "-b:a", "128k", "-ac", "2"]
        return [
            "-hide_banner", "-loglevel", "error", "-nostdin", *SAFE, "-ss", str(start), "-i", str(source), "-t", f"{length:.3f}",
            "-map", "0:V:0", "-vf", picture, "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-bf", "0",
            "-maxrate", str(most), "-bufsize", str(most * 2), "-force_key_frames", f"expr:gte(t,n_forced*{PIECE})", "-sc_threshold", "0",
            *(sound if video.sound else []), "-map_metadata", "-1", "-output_ts_offset", str(start + 1),
            "-f", "hls", "-hls_time", str(PIECE), "-hls_list_size", "0", "-hls_flags", "temp_file", "-start_number", str(run.start),
            "-hls_segment_filename", str(run.work / "%d.ts"), str(run.work / "list.m3u8"),
        ]  # fmt: skip

    def _make_room(self) -> None:
        found = []
        for path in self.folder.glob("*/*/*.ts"):
            try:
                info = path.stat()
                found.append((info.st_mtime, info.st_size, path))
            except OSError:
                pass  # deleted just now
        used, free = sum(size for _, size, _ in found), shutil.disk_usage(self.folder).free
        limit = min(CACHE_LIMIT, (used + free) // 10)  # a tenth of what is free on a small or full disk
        if used > limit:
            for _, size, path in sorted(found):
                if used <= limit * 0.8:
                    break
                try:
                    path.unlink()
                    used, free = used - size, free + size
                except OSError:
                    pass  # it is being sent to someone
        if free < FREE_SPACE_RESERVE:
            raise CloudError(507, "The server's disk is full.", "disk_full")


NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
