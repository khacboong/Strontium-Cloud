"""Smaller versions of videos. The pieces are made by the real ffmpeg."""

import re
import subprocess

import pytest

from strontium.server.videos import Video, find_ffmpeg, read_video


def make(path, *options, size="1920x1080", seconds=11, sound=True):
    """A moving picture with a tone."""
    command = [find_ffmpeg(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30:duration={seconds}"]
    if sound:
        command += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "aac"]
    subprocess.run([*command, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", *options, str(path)], check=True)
    return path.read_bytes()


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    return make(tmp_path_factory.mktemp("clip") / "clip.mp4", "-crf", "40")


def looked_at(data, tmp_path):
    """Size, first and last moment, and the number of pictures of a piece."""
    path = tmp_path / "piece.ts"
    path.write_bytes(data)
    text = subprocess.run([find_ffmpeg(), "-hide_banner", "-copyts", "-i", str(path), "-map", "0:v", "-vf", "showinfo", "-f", "null", "-"],
                          capture_output=True).stderr.decode()  # fmt: skip
    times = [float(t) for t in re.findall(r"pts_time:([\d.]+)", text)]
    return re.search(r" (\d+x\d+)[ ,]", text)[1], times[0], times[-1], len(times)


def test_a_video_in_other_qualities(owner, clip, tmp_path):
    node = owner.upload("clip.mp4", clip)
    base = f"/nodes/{node['id']}/video"
    info = owner("GET", base)
    assert info["qualities"] == [1080, 720, 480, 360, 240] and info["browser"] and 10.9 < info["duration"] < 11.2
    assert re.findall(r"^\d+\.m3u8$", owner("GET", f"{base}/all.m3u8").decode(), re.M) == ["1080.m3u8", "720.m3u8", "480.m3u8", "360.m3u8", "240.m3u8"]
    playlist = owner("GET", f"{base}/360.m3u8").decode()
    assert re.findall(r"^360-\d\.ts$", playlist, re.M) == ["360-0.ts", "360-1.ts", "360-2.ts"] and "#EXT-X-ENDLIST" in playlist

    # Someone who starts in the middle gets the same cuts as someone who watches from the start.
    size, first, last, count = looked_at(owner("GET", f"{base}/360-1.ts"), tmp_path)
    assert size == "640x360" and count == 120
    size, begin, end, count = looked_at(owner("GET", f"{base}/360-0.ts"), tmp_path)
    assert count == 120 and abs(first - begin - 4) < 0.02 and abs(first - end - 1 / 30) < 0.02
    size, begin, end, count = looked_at(owner("GET", f"{base}/240-2.ts"), tmp_path)
    assert size == "426x240" and abs(begin - first - 4) < 0.02 and count >= 89

    owner("GET", f"{base}/360-3.ts", 404)
    owner("GET", f"{base}/333.m3u8", 404)
    owner("GET", f"{base}/..%2f360.m3u8", 404)
    owner("GET", f"/nodes/{owner.upload('a.txt', b'a')['id']}/video", 415)


def test_a_video_without_sound_and_one_that_stands_upright(owner, tmp_path):
    node = owner.upload("up.mp4", make(tmp_path / "up.mp4", size="720x1280", seconds=2, sound=False))
    assert owner("GET", f"/nodes/{node['id']}/video")["qualities"] == [720, 480, 360, 240]
    assert looked_at(owner("GET", f"/nodes/{node['id']}/video/480-0.ts"), tmp_path)[0] == "480x854"


def test_what_ffmpeg_says():
    start = "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'x':\n  Duration: 01:02:03.50, start: 0.000000, bitrate: 1 kb/s\n"
    phone = start + (
        "  Stream #0:0[0x1](und): Video: hevc (Main 10) (hvc1 / 0x31637668), yuv420p10le(tv, bt2020nc/bt2020/arib-std-b67), 3840x2160, 9000 kb/s, 29.97 fps, 30 tbr\n"
        "      displaymatrix: rotation of -90.00 degrees\n  Stream #0:1[0x2](und): Audio: aac (LC) (mp4a / 0x6134706D), 44100 Hz, stereo\n"
    )
    assert read_video(phone) == Video(3723.5, 2160, 3840, 29.97, True, False)
    assert read_video(phone).qualities == [1080, 720, 480, 360, 240] and read_video(phone).size(1080) == (1080, 1920)
    film = start + "  Stream #0:0: Video: h264 (High), yuv420p(tv, bt709, progressive), 1920x800 [SAR 1:1 DAR 12:5], 23.98 fps\n"
    assert read_video(film).quality == 1080 and read_video(film).size(720) == (1280, 534) and read_video(film).browser
    dvd = start + "  Stream #0:0: Video: mpeg2video (Main), yuv420p(tv), 720x576 [SAR 64:45 DAR 16:9], 25 fps\n"
    assert read_video(dvd).qualities == [576, 480, 360, 240] and not read_video(dvd).browser
    cover = start + "  Stream #0:0: Video: mjpeg, yuvj420p, 600x600, 90k tbr (attached pic)\n"
    assert read_video(cover) is None and read_video("Invalid data") is None


def test_a_playlist_that_calls_itself_a_video_is_not_opened(owner, tmp_path):
    """Otherwise it could show other files of the server's computer."""
    secret = tmp_path / "secret.mp4"
    make(secret, seconds=2, size="320x240")
    for text in (f"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\nfile://{secret}\n#EXT-X-ENDLIST\n", f"ffconcat version 1.0\nfile '{secret}'\n"):
        node = owner.upload("trick.mp4", text.encode(), on_conflict="rename")
        owner("GET", f"/nodes/{node['id']}/video", 415)
        owner("GET", f"/nodes/{node['id']}/video/240-0.ts", 415)


def test_who_may_watch(owner, bob, home, clip):
    node = owner.upload("clip.mp4", clip)
    for part in ("", "/all.m3u8", "/240.m3u8", "/240-0.ts"):
        bob("GET", f"/nodes/{node['id']}/video{part}", 404)
    link = owner("POST", f"/nodes/{node['id']}/links", json={})["path"].split("/")[-1]
    base = f"/api/public/{link}/video"
    assert home.get(base).json()["qualities"][0] == 1080
    line = home.get(f"{base}/240.m3u8").text.splitlines()[6]
    assert line == f"240-0.ts?node={node['id']}" and home.get(f"{base}/{line}").status_code == 200
    other = owner.upload("other.mp4", clip + b"x")
    assert home.get(f"{base}/240-0.ts?node={other['id']}").status_code == 404


def test_the_cache_is_emptied(owner, cloud, clip, monkeypatch):
    node = owner.upload("clip.mp4", clip)
    owner("GET", f"/nodes/{node['id']}/video/240-0.ts")
    folder = cloud.files.videos / node["sha256"]
    assert (folder / "240" / "0.ts").exists()
    monkeypatch.setattr("strontium.server.videos.CACHE_LIMIT", 1)
    monkeypatch.setattr("strontium.server.videos.FREE_SPACE_RESERVE", 1 << 60)
    owner("GET", f"/nodes/{node['id']}/video/360-0.ts", 507)
    assert not list(folder.glob("*/*.ts"))
    owner("GET", f"/nodes/{node['id']}/video/240-0.ts", 507)
    monkeypatch.undo()
    owner("GET", f"/nodes/{node['id']}/video/240-0.ts")
    owner("DELETE", f"/nodes/{node['id']}")
    owner("DELETE", f"/nodes/{node['id']}?forever=true")
    assert not list(folder.glob("*/*.ts"))
