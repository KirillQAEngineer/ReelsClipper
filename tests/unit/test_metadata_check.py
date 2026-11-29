from __future__ import annotations

from typing import Any

from reelsclipper.core.metadata_check import (
    ClipFacts,
    ProbeTags,
    byte_needles,
    check_clip,
    find_in_chunks,
    sensitive_values,
)

SOURCE_PROBE: dict[str, Any] = {
    "format": {
        "tags": {
            "major_brand": "isom",
            "title": "Секретное название исходника",
            "artist": "Канал Автора",
            "comment": "ab",  # короче 3 символов: не учитывается
            "creation_time": "2021-05-04T03:02:01.000000Z",
            "encoder": "Lavf60.16.100",
            "location": "+55.7558+037.6173/",
        }
    },
    "streams": [
        {"codec_type": "video", "tags": {"language": "und", "handler_name": "VideoHandler"}},
        {"codec_type": "video", "disposition": {"attached_pic": 1}},
    ],
    "chapters": [{"tags": {"title": "Глава исходника"}}],
}
INFO = {
    "title": "Секретное название исходника",
    "id": "dQw4w9WgXcQ",
    "uploader": "Канал Автора",
    "webpage_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
}


def _clean_probe(creation: str = "2026-11-29T19:05:12.000000Z", **tags: str) -> dict[str, Any]:
    return {
        "format": {
            "tags": {
                "major_brand": "isom",
                "creation_time": creation,
                "comment": "5f1c8a6e-1234-4abc-9def-0123456789ab",
                **tags,
            }
        },
        "streams": [
            {"codec_type": "video", "tags": {"handler_name": "VideoHandler", "language": "und"}},
            {"codec_type": "audio", "tags": {"handler_name": "SoundHandler", "language": "und"}},
        ],
        "chapters": [],
    }


def _facts(probe: dict[str, Any], **kw: Any) -> ClipFacts:
    base = {
        "uid": "5f1c8a6e-1234-4abc-9def-0123456789ab",
        "creation_time": "2026-11-29T19:05:12.000Z",
    }
    return ClipFacts(ProbeTags.from_ffprobe(probe), **(base | kw))


SRC = ProbeTags.from_ffprobe(SOURCE_PROBE)


def test_probe_tags_parsing() -> None:
    assert SRC.chapters == 1 and SRC.attached_pic
    assert SRC.creation_time == "2021-05-04T03:02:01.000000Z"
    assert SRC.tags["chapter0:title"] == "Глава исходника"


def test_sensitive_values_skip_neutral_and_short() -> None:
    values = sensitive_values(SRC, INFO)
    assert "Секретное название исходника" in values
    assert "Глава исходника" in values
    assert "dQw4w9WgXcQ" in values
    for neutral in ("isom", "und", "VideoHandler", "ab", "Lavf60.16.100"):
        assert neutral not in values


def test_clean_clip_passes() -> None:
    check = check_clip(SRC, INFO, _facts(_clean_probe()))
    assert check.passed and check.leaked_fields == []
    assert check.tools == ["ffprobe", "bytes"]


def test_leaked_tag_detected() -> None:
    probe = _clean_probe(title="Секретное название исходника")
    check = check_clip(SRC, INFO, _facts(probe))
    assert not check.passed and "тег: title" in check.leaked_fields


def test_leak_inside_other_tag_value() -> None:
    probe = _clean_probe(description="Смотри: Секретное название исходника, часть 2")
    assert "тег: title" in check_clip(SRC, INFO, _facts(probe)).leaked_fields


def test_chapters_cover_and_device_keys() -> None:
    probe = _clean_probe(location="+55.75+037.61/", **{"com.apple.quicktime.make": "Apple"})
    probe["chapters"] = [{"tags": {"title": "x"}}]
    probe["streams"].append({"codec_type": "video", "disposition": {"attached_pic": 1}})
    leaked = check_clip(SRC, INFO, _facts(probe)).leaked_fields
    assert "главы" in leaked and "обложка" in leaked
    assert "тег: location" in leaked and "тег: com.apple.quicktime.make" in leaked


def test_creation_time_rules() -> None:
    same = _clean_probe(creation="2021-05-04T03:02:01.000000Z")
    assert "creation_time" in check_clip(SRC, INFO, _facts(same)).leaked_fields
    missing = _clean_probe()
    del missing["format"]["tags"]["creation_time"]
    assert check_clip(SRC, INFO, _facts(missing)).leaked_fields == [
        "creation_time: нет нового значения"
    ]
    facts = _facts(_clean_probe())
    dup = check_clip(SRC, INFO, facts, others=[(facts.creation_time, "other-uid")])
    assert dup.leaked_fields == ["creation_time: повтор"]
    dup_uid = check_clip(SRC, INFO, facts, others=[("2000-01-01", facts.uid)])
    assert dup_uid.leaked_fields == ["uid: повтор"]


def test_bytes_search_utf8_utf16_and_chunk_boundary() -> None:
    needles = byte_needles(INFO, extra={"Глава исходника": "chapter"})
    title = INFO["title"]
    data_utf8 = b"\x00" * 100 + title.encode("utf-8") + b"\x00" * 100
    chunks = [data_utf8[:110], data_utf8[110:]]  # строка разрезана между кусками
    assert find_in_chunks(chunks, needles) == {"title"}
    data_utf16 = b"xx" + INFO["id"].encode("utf-16-le") + b"yy"
    assert find_in_chunks([data_utf16], needles) == {"id"}
    assert find_in_chunks([b"clean"], needles) == set()
    assert find_in_chunks(["Глава исходника".encode("utf-16-be")], needles) == {"chapter"}
    assert find_in_chunks([b"x"], {}) == set()


def test_bytes_findings_fail_check() -> None:
    facts = _facts(_clean_probe(), found_in_bytes={"title", "id"})
    check = check_clip(SRC, INFO, facts)
    assert check.leaked_fields == ["байты: id", "байты: title"]


def test_exiftool_extra_check() -> None:
    clean = check_clip(SRC, INFO, _facts(_clean_probe(), exiftool={"QuickTime:Title": "новое"}))
    assert clean.passed and clean.tools == ["ffprobe", "bytes", "exiftool"]
    dirty = check_clip(
        SRC,
        INFO,
        _facts(
            _clean_probe(),
            exiftool={"XMP:Description": "Канал Автора", "Composite:GPSPosition": "55 N"},
        ),
    )
    assert "exiftool: artist" in dirty.leaked_fields
    assert "exiftool: Composite:GPSPosition" in dirty.leaked_fields
