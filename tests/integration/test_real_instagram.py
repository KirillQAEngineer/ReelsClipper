"""T049: боевая публикация одного Reel в аккаунт владельца.

В CI не запускается (маркер ``instagram``). Публикует настоящий Reel, поэтому нужен явный
флаг. Запуск на ПК владельца после ``reelsclipper ig login`` и подготовки задачи:

    REELSCLIPPER_IG_REAL=1 uv run pytest -m instagram -s

Задача берётся из ``REELSCLIPPER_IG_TEST_JOB`` (id), иначе последняя. Публикуется её
первый Reel с подготовленным описанием.
"""

from __future__ import annotations

import os
import time

import pytest

from reelsclipper import services
from reelsclipper.adapters.ffmpeg import FFmpeg
from reelsclipper.adapters.instagram import InstagramClient
from reelsclipper.config import load_settings
from reelsclipper.core.reels_limits import publish_problems
from reelsclipper.stages.prepare import load_assets
from reelsclipper.store import Store

pytestmark = pytest.mark.instagram


def test_real_publish_one_reel() -> None:
    if os.environ.get("REELSCLIPPER_IG_REAL") != "1":
        pytest.skip("боевая публикация только с REELSCLIPPER_IG_REAL=1")
    settings = load_settings()
    with Store(settings.db_path) as store:
        account = store.get_account()
    token = services.account_token(settings, account)
    if not token:
        pytest.skip("нет токена: reelsclipper ig login")
    with Store(settings.db_path) as store:
        job_id = os.environ.get("REELSCLIPPER_IG_TEST_JOB")
        job = store.get_job(job_id) if job_id else store.last_job()
    if account is None or job is None:
        pytest.skip("нужны подключённый аккаунт и подготовленная задача")
    assets = load_assets(job)
    if not assets:
        pytest.skip(f"задача {job.id} не подготовлена: reelsclipper stage prepare {job.id}")
    asset = assets[0]
    reel = job.job_dir / asset.file
    assert publish_problems(FFmpeg().probe(reel), reel.stat().st_size, asset.caption) == []

    with InstagramClient(token, settings.ig_api_version, user_id=account.ig_user_id) as ig:
        me = ig.me()
        assert me["account_type"] in ("BUSINESS", "MEDIA_CREATOR")
        used, total = ig.publishing_limit()
        assert used < total, "суточный лимит публикаций исчерпан"
        container = ig.create_reel_container(asset.caption, asset.thumb_offset_ms)
        ig.upload(container, reel)
        for _ in range(30):
            code, detail = ig.container_status(container)
            if code != "IN_PROGRESS":
                break
            time.sleep(20)
        assert code == "FINISHED", detail
        media_id = ig.publish(container)
        link = ig.permalink(media_id)
    print(f"\nОпубликован Reel: {link}")
    assert link.startswith("https://www.instagram.com/")
