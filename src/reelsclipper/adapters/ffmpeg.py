"""ffmpeg/ffprobe: проверка, probe, WAV, сцены и движение, кодирование, перепаковка (R3, R7, R8)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from reelsclipper.core.banners import Overlay, overlay_graph

SCDET_THRESHOLD = 10
ANALYSIS_WIDTH = 320
ANALYSIS_FPS = 10


class FFmpegError(RuntimeError):
    pass


@dataclass(frozen=True)
class StreamInfo:
    width: int
    height: int
    fps: float
    duration_s: float
    has_audio: bool


def _run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, **kw)
    except subprocess.TimeoutExpired:
        raise FFmpegError(f"{Path(cmd[0]).name} не уложился в {kw.get('timeout')} с") from None
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()[-3:]
        raise FFmpegError(f"{Path(cmd[0]).name} завершился с ошибкой: {' | '.join(tail)}")
    return proc


def low_priority_kwargs() -> dict[str, Any]:
    """Процесс ffmpeg с пониженным приоритетом, чтобы ПК оставался отзывчивым (R4 фичи 002)."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)}
    return {"preexec_fn": lambda: os.nice(10)}


TG_AUDIO_KBPS = 96
TG_MIN_VIDEO_KBPS = 250  # ниже картинка рассыпается: лучше отправить обложку со ссылкой
TG_SAFETY = 0.94  # запас на контейнер и разброс битрейта


def tg_video_kbps(duration_s: float, target_bytes: int) -> int:
    """Битрейт видео, при котором ролик заведомо уложится в ``target_bytes``."""
    if duration_s <= 0:
        return 0
    total = target_bytes * 8 * TG_SAFETY / duration_s / 1000
    return int(total - TG_AUDIO_KBPS)


def half_cores() -> int:
    return max(1, (os.cpu_count() or 2) // 2)


def _fps(rate: str | None) -> float:
    if not rate or rate in ("0/0", "0"):
        return 0.0
    if "/" in rate:
        num, den = rate.split("/", 1)
        return float(num) / float(den) if float(den) else 0.0
    return float(rate)


IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")


def _seek_input(src: Path, at_s: float) -> list[str]:
    """Вход с переходом к ``at_s``; картинка подаётся как бесконечный кадр (``-loop 1``)."""
    if src.suffix.lower() in IMAGE_SUFFIXES:
        return ["-loop", "1", "-i", str(src.resolve())]
    return ["-ss", f"{max(at_s, 0.0):.3f}", "-i", str(src.resolve())]


class FFmpeg:
    def __init__(self, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> None:
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe

    # --- окружение ------------------------------------------------------------------

    def available(self) -> bool:
        return shutil.which(self.ffmpeg) is not None and shutil.which(self.ffprobe) is not None

    def version(self) -> str | None:
        if not self.available():
            return None
        out = _run([self.ffmpeg, "-version"]).stdout.splitlines()
        return out[0] if out else None

    def has_filter(self, name: str) -> bool:
        """Есть ли в сборке ffmpeg фильтр (``ass`` нужен для субтитров фичи 002)."""
        if not self.available():
            return False
        out = _run([self.ffmpeg, "-hide_banner", "-filters"]).stdout
        return any(line.split()[1:2] == [name] for line in out.splitlines() if line.strip())

    # --- чтение ---------------------------------------------------------------------

    def probe(self, path: Path) -> dict[str, Any]:
        out = _run(
            [
                self.ffprobe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                "-show_chapters",
                str(path),
            ]
        ).stdout
        data: dict[str, Any] = json.loads(out)
        return data

    def stream_info(self, path: Path) -> StreamInfo:
        data = self.probe(path)
        streams = data.get("streams") or []
        video = next(
            (
                s
                for s in streams
                if s.get("codec_type") == "video"
                and not (s.get("disposition") or {}).get("attached_pic")
            ),
            None,
        )
        if video is None:
            raise FFmpegError("В файле нет видеопотока")
        fps = _fps(video.get("avg_frame_rate")) or _fps(video.get("r_frame_rate")) or 30.0
        duration = float((data.get("format") or {}).get("duration") or video.get("duration") or 0)
        return StreamInfo(
            width=int(video["width"]),
            height=int(video["height"]),
            fps=fps,
            duration_s=duration,
            has_audio=any(s.get("codec_type") == "audio" for s in streams),
        )

    def stream_durations(self, path: Path) -> tuple[float, float | None]:
        """Длительности видео- и аудиопотока (для сверки синхронности, FR-015)."""
        streams = self.probe(path).get("streams") or []
        v = next(s for s in streams if s.get("codec_type") == "video")
        a = next((s for s in streams if s.get("codec_type") == "audio"), None)
        return float(v.get("duration") or 0), float(a["duration"]) if a else None

    # --- анализ ---------------------------------------------------------------------

    def extract_wav(self, src: Path, dest: Path) -> Path:
        _run(
            [
                self.ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-y",
                "-i",
                str(src),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                "-f",
                "wav",
                str(dest),
            ]
        )
        return dest

    def scenes_and_motion(
        self, src: Path, window_s: float = 0.5
    ) -> tuple[list[float], list[float]]:
        """Один проход: смены сцен ``scdet`` и средняя разница кадров (YDIF) на окно."""
        flt = (
            f"fps={ANALYSIS_FPS},scale={ANALYSIS_WIDTH}:-2,"
            f"scdet=threshold={SCDET_THRESHOLD},signalstats,metadata=mode=print:file=-"
        )
        proc = _run(
            [
                self.ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-i",
                str(src),
                "-an",
                "-vf",
                flt,
                "-f",
                "null",
                "-",
            ]
        )
        return parse_frame_metadata(proc.stdout, window_s)

    # --- запись ---------------------------------------------------------------------

    def start_encoder(
        self,
        dest: Path,
        *,
        width: int,
        height: int,
        fps: float,
        audio_src: Path,
        start_s: float,
        duration_s: float,
        has_audio: bool = True,
    ) -> subprocess.Popen[bytes]:
        """ffmpeg читает сырые кадры BGR из stdin, звук берёт из исходника (R7)."""
        cmd = [
            self.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{width}x{height}",
            "-r",
            f"{fps:g}",
            "-i",
            "-",
        ]
        if has_audio:
            cmd += ["-ss", f"{start_s:.3f}", "-t", f"{duration_s:.3f}", "-i", str(audio_src)]
        else:
            cmd += [
                "-f",
                "lavfi",
                "-t",
                f"{duration_s:.3f}",
                "-i",
                "anullsrc=channel_layout=stereo:sample_rate=48000",
            ]
        cmd += [
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-profile:v",
            "high",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ar",
            "48000",
            "-movflags",
            "+faststart",
            str(dest),
        ]
        return subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    @staticmethod
    def finish_encoder(proc: subprocess.Popen[bytes]) -> None:
        stdin: IO[bytes] | None = proc.stdin
        if stdin is not None:
            stdin.close()
        err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
        if proc.wait() != 0:
            raise FFmpegError(f"Кодирование клипа не удалось: {err.strip()[-300:]}")

    def burn_ass(
        self,
        src: Path,
        ass_name: str,
        workdir: Path,
        dest: Path,
        fps: float,
        preset: str = "medium",
        still: Path | None = None,
        still_s: float = 0.5,
        size: tuple[int, int] = (1080, 1920),
        has_audio: bool = True,
        overlays: Sequence[Overlay] = (),
    ) -> Path:
        """Вшивает субтитры и хук из ASS-файла (research.md R4 фичи 002).

        ffmpeg запускается в ``workdir``, где лежат ``ass_name`` и папка ``fonts``: так путь
        в фильтре не нужно экранировать. Звук копируется, видео H.264 High CRF 20, закрытые
        GOP по 2 с, ``+faststart``; половина ядер и пониженный приоритет.

        ``still`` (фича 004, R11): картинка-обложка ставится стоп-кадром на ``still_s``
        секунд перед клипом в том же проходе кодека; звук сдвигается тишиной и
        перекодируется в AAC.
        """
        gop = max(1, round(fps * 2)) if fps > 0 else 60
        rate = f"{fps:.3f}" if fps > 0 else "30"
        first_banner = 1 if still is None else 2
        banner_graph, banner_out = overlay_graph(first_banner, overlays)
        banner_inputs = [a for o in overlays for a in ("-i", str(o.path.resolve()))]
        head = f"{banner_graph};" if banner_graph else ""
        if still is None and not overlays:
            video_args = ["-vf", f"ass=filename={ass_name}:fontsdir=fonts", "-map", "0:v:0"]
            audio_args = ["-map", "0:a:0?", "-c:a", "copy"]
            inputs = ["-i", str(src.resolve())]
        elif still is None:
            # Баннеры (фича 005, US6): картинки под субтитрами и заголовком.
            graph = f"{head}[{banner_out}]ass=filename={ass_name}:fontsdir=fonts,format=yuv420p[v]"
            video_args = ["-filter_complex", graph, "-map", "[v]"]
            audio_args = ["-map", "0:a:0?", "-c:a", "copy"]
            inputs = ["-i", str(src.resolve()), *banner_inputs]
        else:
            w, h = size
            graph = (
                f"{head}[{banner_out}]ass=filename={ass_name}:fontsdir=fonts,setsar=1,"
                "format=yuv420p[main];"
                f"[1:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                f"setsar=1,fps={rate},format=yuv420p,trim=duration={still_s},"
                "setpts=PTS-STARTPTS[st];[st][main]concat=n=2:v=1:a=0[v]"
            )
            if has_audio:
                ms = round(still_s * 1000)
                graph += f";[0:a]adelay={ms}:all=1[a]"
                audio_args = ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"]
            else:
                audio_args = []
            video_args = ["-filter_complex", graph, "-map", "[v]"]
            inputs = [
                "-i",
                str(src.resolve()),
                "-loop",
                "1",
                "-t",
                f"{still_s + 0.2:.3f}",
                "-i",
                str(still.resolve()),
                *banner_inputs,
            ]
        _run(
            [
                self.ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-y",
                *inputs,
                *video_args,
                "-map_metadata",
                "-1",
                "-map_chapters",
                "-1",
                "-c:v",
                "libx264",
                "-preset",
                preset,
                "-crf",
                "20",
                "-profile:v",
                "high",
                "-pix_fmt",
                "yuv420p",
                "-g",
                str(gop),
                "-flags",
                "+cgop",
                "-threads",
                str(half_cores()),
                *audio_args,
                "-movflags",
                "+faststart",
                str(dest.resolve()),
            ],
            cwd=workdir,
            **low_priority_kwargs(),
        )
        return dest

    def render_cover(
        self, src: Path, at_s: float, ass_name: str, workdir: Path, dest: Path
    ) -> Path:
        """Один кадр 1080×1920 с заголовком из ASS в JPEG (фича 004, R5).

        Видео не перекодируется: ffmpeg берёт кадр в момент ``at_s`` и накладывает заголовок
        тем же libass, что и подготовка, поэтому предпросмотр совпадает с итоговой обложкой.
        """
        _run(
            [
                self.ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-y",
                *_seek_input(src, at_s),
                "-frames:v",
                "1",
                "-vf",
                "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
                f"ass=filename={ass_name}:fontsdir=fonts",
                "-q:v",
                "3",
                "-map_metadata",
                "-1",
                str(dest.resolve()),
            ],
            cwd=workdir,
        )
        return dest

    def render_banner_frame(
        self,
        src: Path,
        at_s: float,
        ass_name: str,
        workdir: Path,
        dest: Path,
        overlays: Sequence[Overlay] = (),
    ) -> Path:
        """Кадр Reel в момент ``at_s`` с баннерами, субтитрами и заголовком (US6, FR-053).

        ``-copyts`` сохраняет время клипа после перехода, поэтому ``enable`` у картинок и
        события ASS срабатывают как в готовом Reel, а кодек не трогает весь ролик.
        """
        graph, out = overlay_graph(1, overlays)
        head = f"{graph};" if graph else ""
        _run(
            [
                self.ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-y",
                "-ss",
                f"{max(at_s, 0.0):.3f}",
                "-copyts",
                "-i",
                str(src.resolve()),
                *[a for o in overlays for a in ("-i", str(o.path.resolve()))],
                "-filter_complex",
                f"{head}[{out}]ass=filename={ass_name}:fontsdir=fonts[v]",
                "-map",
                "[v]",
                "-frames:v",
                "1",
                "-q:v",
                "3",
                "-map_metadata",
                "-1",
                str(dest.resolve()),
            ],
            cwd=workdir,
        )
        return dest

    def render_poster_cover(
        self, poster: Path, ass_name: str, workdir: Path, dest: Path, dark_share: float = 0.45
    ) -> Path:
        """Обложка фильма 1080×1920 из постера (фича 004, R12).

        Постер масштабируется по высоте и обрезается по центру до 9:16, верхние
        ``dark_share`` кадра плавно затемняются (до 70%), поверх ASS с названием, жанром и
        годом. Тот же libass и шрифт, что у заголовков Reels.
        """
        f = f"if(lt(Y,H*{dark_share}),0.3+0.7*Y/(H*{dark_share}),1)"
        _run(
            [
                self.ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-y",
                "-i",
                str(poster.resolve()),
                "-frames:v",
                "1",
                "-vf",
                "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
                f"format=rgb24,geq=r='r(X,Y)*{f}':g='g(X,Y)*{f}':b='b(X,Y)*{f}',"
                f"ass=filename={ass_name}:fontsdir=fonts",
                "-q:v",
                "3",
                "-map_metadata",
                "-1",
                str(dest.resolve()),
            ],
            cwd=workdir,
        )
        return dest

    def extract_frame(self, src: Path, at_ms: int, dest: Path) -> Path:
        """Один кадр в JPEG: превью обложки Reel (кадр ``thumb_offset``)."""
        _run(
            [
                self.ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-y",
                "-ss",
                f"{at_ms / 1000:.3f}",
                "-i",
                str(src),
                "-frames:v",
                "1",
                "-q:v",
                "3",
                "-map_metadata",
                "-1",
                str(dest),
            ]
        )
        return dest

    def cut_head(self, src: Path, dest: Path, seconds: float) -> Path:
        """Первые ``seconds`` секунд без перекодирования, метаданные сброшены (#116)."""
        _run(
            [
                self.ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-y",
                "-i",
                str(src),
                "-t",
                f"{seconds:.2f}",
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-c",
                "copy",
                "-map_metadata",
                "-1",
                "-map_metadata:s",
                "-1",
                "-map_chapters",
                "-1",
                "-fflags",
                "+bitexact",
                "-flags:v",
                "+bitexact",
                "-flags:a",
                "+bitexact",
                "-movflags",
                "+faststart",
                str(dest),
            ]
        )
        return dest

    def compress_to_size(self, src: Path, dest: Path, duration_s: float, target_bytes: int) -> Path:
        """Облегчённая копия Reel не больше ``target_bytes`` (лимит Telegram, #109).

        Один проход с битрейтом, посчитанным из длины ролика; тот же кадр 9:16, метаданные
        сброшены, процесс низкого приоритета и на половине ядер (Mac на 8 ГБ).
        """
        kbps = tg_video_kbps(duration_s, target_bytes)
        tags = self.probe(src).get("format", {}).get("tags", {}) or {}
        if kbps < TG_MIN_VIDEO_KBPS:
            raise FFmpegError(f"ролик {duration_s:.0f} с не сжать до лимита: битрейт {kbps} кбит/с")
        encoded = dest.with_name(f"{dest.name}.enc.mp4")
        _run(
            [
                self.ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-y",
                "-i",
                str(src),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-b:v",
                f"{kbps}k",
                "-maxrate",
                f"{int(kbps * 1.2)}k",
                "-bufsize",
                f"{kbps * 2}k",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                f"{TG_AUDIO_KBPS}k",
                "-threads",
                str(half_cores()),
                "-map_metadata",
                "-1",
                "-map_metadata:s",
                "-1",
                "-map_chapters",
                "-1",
                "-fflags",
                "+bitexact",
                "-flags:v",
                "+bitexact",
                "-flags:a",
                "+bitexact",
                "-movflags",
                "+faststart",
                str(encoded),
            ],
            timeout=max(600.0, duration_s * 20),
            **low_priority_kwargs(),
        )
        try:
            # libx264 пишет «encoder» в поток: чистая перепаковка с метаданными Reel (принцип IV).
            self.remux_clean(
                encoded,
                dest,
                creation_time=str(tags.get("creation_time") or ""),
                uid=str(tags.get("comment") or ""),
            )
        finally:
            encoded.unlink(missing_ok=True)
        return dest

    def fit_media(
        self,
        src: Path,
        dest: Path,
        *,
        width: int,
        height: int,
        photo_seconds: float | None = None,
        max_seconds: float | None = None,
    ) -> Path:
        """Пункт поста в видео ``width``x``height``: вписан целиком, поля закрашены размытым фоном.

        Фото (``photo_seconds``) становится видео заданной длины с тихой звуковой дорожкой,
        чтобы Instagram не отклонил ролик. Видео перекодируется, длиннее ``max_seconds``
        обрезается. Метаданные сброшены (B3).
        """
        vf = (
            f"split[a][b];[a]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},boxblur=24:6[bg];"
            f"[b]scale={width}:{height}:force_original_aspect_ratio=decrease[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,fps=30,format=yuv420p"
        )
        cmd = [self.ffmpeg, "-hide_banner", "-nostdin", "-y"]
        if photo_seconds is not None:
            cmd += ["-loop", "1", "-framerate", "30", "-t", f"{photo_seconds:.2f}", "-i", str(src)]
            cmd += [
                "-f",
                "lavfi",
                "-t",
                f"{photo_seconds:.2f}",
                "-i",
                "anullsrc=channel_layout=stereo:sample_rate=48000",
                "-filter_complex",
                f"[0:v]{vf}[v]",
                "-map",
                "[v]",
                "-map",
                "1:a:0",
            ]
        else:
            cmd += ["-i", str(src)]
            if max_seconds is not None:
                cmd += ["-t", f"{max_seconds:.2f}"]
            cmd += ["-filter_complex", f"[0:v:0]{vf}[v]", "-map", "[v]", "-map", "0:a:0?"]
        cmd += [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "21",
            "-profile:v",
            "high",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ar",
            "48000",
            "-shortest",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-fflags",
            "+bitexact",
            "-flags:v",
            "+bitexact",
            "-flags:a",
            "+bitexact",
            "-movflags",
            "+faststart",
            str(dest),
        ]
        _run(cmd)
        return dest

    def remux_clean(self, src: Path, dest: Path, *, creation_time: str, uid: str) -> Path:
        """Перепаковка без перекодирования с полным сбросом метаданных (R8)."""
        _run(
            [
                self.ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-y",
                "-i",
                str(src),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0",
                "-c",
                "copy",
                "-map_metadata",
                "-1",
                "-map_metadata:s",
                "-1",
                "-map_chapters",
                "-1",
                "-fflags",
                "+bitexact",
                "-flags:v",
                "+bitexact",
                "-flags:a",
                "+bitexact",
                "-metadata",
                f"creation_time={creation_time}",
                "-metadata",
                f"comment={uid}",
                "-metadata:s:v",
                "handler_name=VideoHandler",
                "-metadata:s:a",
                "handler_name=SoundHandler",
                "-movflags",
                "+faststart",
                str(dest),
            ]
        )
        return dest


_PTS = re.compile(r"pts_time:([0-9.]+)")
_YDIF = re.compile(r"lavfi\.signalstats\.YDIF=([0-9.]+)")
_SCD = re.compile(r"lavfi\.scd\.time=([0-9.]+)")


def parse_frame_metadata(text: str, window_s: float) -> tuple[list[float], list[float]]:
    """Разбор вывода ``metadata=mode=print``: смены сцен и YDIF, усреднённый по окнам."""
    cuts: list[float] = []
    sums: dict[int, list[float]] = {}
    t = 0.0
    for line in text.splitlines():
        if m := _PTS.search(line):
            t = float(m.group(1))
        elif m := _YDIF.search(line):
            sums.setdefault(int(t / window_s), []).append(float(m.group(1)))
        elif m := _SCD.search(line):
            cuts.append(float(m.group(1)))
    if not sums:
        return cuts, []
    size = max(sums) + 1
    motion = [sum(sums[i]) / len(sums[i]) if i in sums else 0.0 for i in range(size)]
    return cuts, motion
