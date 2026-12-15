"""Один клип в несколько аккаунтов: копия задачи под аккаунт (A5, #144, спека #140)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

import pytest

from reelsclipper import services, templates, variants
from reelsclipper.config import Settings
from reelsclipper.models import IgAccount, IgAccountType, JobStatus, Stage, utcnow
from reelsclipper.stages.prepare import load_assets, load_captions
from tests.conftest import SyntheticVideo
from tests.fakes import FakeCaptionLLM
from tests.harness import harness, make_adapters


def second_account(h) -> IgAccount:  # type: ignore[no-untyped-def]
    now = utcnow()
    return h.store.upsert_account(
        IgAccount(
            ig_user_id="222",
            username="second",
            account_type=IgAccountType.BUSINESS,
            token_issued_at=now - timedelta(hours=1),
            token_expires_at=now + timedelta(days=60),
        )
    )


def test_copy_has_own_template_reels_and_publications(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=40.0, fps=24)
    with harness(settings, make_adapters(video, llm=FakeCaptionLLM())) as h:
        job = h.pipeline().run(h.new_job())
        first = h.store.upsert_account(
            IgAccount(
                ig_user_id="111",
                username="first",
                account_type=IgAccountType.BUSINESS,
                token_issued_at=utcnow() - timedelta(hours=1),
                token_expires_at=utcnow() + timedelta(days=60),
            )
        )
        assert first.id
        acc = second_account(h)
        tpl, _ = templates.save(
            h.store,
            settings,
            {
                "name": "Жёлтый",
                "account_key": acc.account_key,
                "caption_formula": "{text}\n\nКанал @second\n\n{hashtags}",
                "cover": {"text_color": "#FFE600"},
                "subs": {"text_color": "#00FF00", "size": 96},
                "banners": [{"kind": "text", "text": "Подписывайся", "banner_id": 1}],
            },
        )
        templates.set_default(h.store, tpl.id or 0)

        copy = variants.copy_for_account(h.store, settings, job, acc, clips=[2])
        assert copy.id != job.id and copy.account_key == acc.account_key
        assert copy.status == JobStatus.DONE
        assert h.store.stage_is_done(copy, Stage.METADATA)
        assert not h.store.stage_is_done(copy, Stage.PREPARE)
        # Исходник и клипы общие (жёсткие ссылки), а не повторная нарезка.
        assert (copy.job_dir / "source/video.mp4").stat().st_ino == (
            job.job_dir / "source/video.mp4"
        ).stat().st_ino
        assert not list((copy.job_dir / "publish").glob("reel_*.mp4"))

        copy = h.pipeline().run(copy, only=Stage.PREPARE)
        mine = load_assets(copy)
        base = {a.clip_index: a for a in load_assets(job)}
        assert {a.clip_index for a in mine} == set(base)
        for a in mine:
            assert a.file != base[a.clip_index].file  # свой файл Reel
            assert a.fingerprint != base[a.clip_index].fingerprint  # свой отпечаток
            assert (
                "Канал @second" in a.caption and "Канал @second" not in base[a.clip_index].caption
            )
            ass = (copy.job_dir / "publish" / f"clip_{a.clip_index:02d}.ass").read_text("utf-8")
            assert "&H0000E6FF" in ass
            # Стиль субтитров и баннер аккаунта применились сами (#145).
            assert "Style: Sub,Montserrat ExtraBold,96,&H0000FF00," in ass
            assert "Подписывайся" in ass
            base_ass = (job.job_dir / "publish" / f"clip_{a.clip_index:02d}.ass").read_text("utf-8")
            assert "Style: Sub,Montserrat ExtraBold,78,&H00FFFFFF," in base_ass
            assert "Подписывайся" not in base_ass
        # Исходная задача не тронута.
        assert "Канал @second" not in load_assets(job)[0].caption

        caps = load_captions(copy)
        assert all(c.account_id == acc.id for c in caps.clips)
        assert [c.index for c in caps.clips if c.publish] == [2]
        added = services.queue_add(h.store, settings, copy, utcnow(), None, None)
        assert [p.clip_index for p in added] == [2]
        assert added[0].account_id == acc.id


def test_copy_rules(settings: Settings, video_factory: Callable[..., SyntheticVideo]) -> None:
    video = video_factory(duration_s=40.0, fps=24)
    with harness(settings, make_adapters(video, llm=FakeCaptionLLM())) as h:
        fresh = h.new_job()
        acc = second_account(h)
        with pytest.raises(variants.VariantError, match="готовых клипов"):
            variants.copy_for_account(h.store, settings, fresh, acc)
        job = h.pipeline().run(h.new_job(url="https://youtu.be/x"))
        # Задача того же аккаунта: копия бессмысленна.
        same = IgAccount(
            id=1,
            ig_user_id=job.account_key.split(":", 1)[-1],
            username="same",
            account_type=IgAccountType.BUSINESS,
            token_issued_at=utcnow() - timedelta(hours=1),
            token_expires_at=utcnow() + timedelta(days=1),
        )
        job = h.store.update_job(job.id, account_key=same.account_key)
        with pytest.raises(variants.VariantError, match="уже оформлена"):
            variants.copy_for_account(h.store, settings, job, same)
        before = len(h.store.list_jobs())
        with pytest.raises(variants.VariantError):
            variants.copy_for_account(h.store, settings, fresh, acc)
        assert len(h.store.list_jobs()) == before  # неудачная копия не оставляет мусора
