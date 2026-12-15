"""Автоответ в Директе (#172): правила, окно 24 часа, один ответ, путь к человеку."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from reelsclipper import dm
from reelsclipper.config import Settings
from reelsclipper.errors import IgAuthError, IgError
from reelsclipper.joblog import JobLog
from reelsclipper.models import IgAccount
from reelsclipper.publisher import Publisher
from reelsclipper.services import ServiceError
from reelsclipper.store import Store
from tests.fakes import FakeInstagram
from tests.publish_helpers import GOOD_PROBE, NOW, connect


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "db.sqlite")


@pytest.fixture
def account(store: Store) -> IgAccount:
    acc = connect(store)
    assert acc.id is not None
    dm.set_enabled(store, acc.id, True, NOW - timedelta(hours=5))
    return acc


def conv(mid: str, sender: str, text: str, ago_h: float = 1) -> dict[str, Any]:
    at = (NOW - timedelta(hours=ago_h)).strftime("%Y-%m-%dT%H:%M:%S+0000")
    return {"id": f"c{mid}", "messages": [{"id": mid, "at": at, "from_id": sender, "text": text}]}


def test_keyword_reply_with_disclosure_and_once(store: Store, account: IgAccount) -> None:
    dm.add_rule(store, account.id or 0, "цена, прайс", "Цена {от 100|от 100} рублей")
    ig = FakeInstagram()
    ig.conversations = [conv("m1", "u1", "Какая ЦЕНА?")]
    res = dm.run_account(store, ig, account, NOW)
    assert res.replied == 1 and ig.sent_dms[0][0] == "u1"
    assert ig.sent_dms[0][1] == "Цена от 100 рублей\n\nЭто автоответ."
    again = dm.run_account(store, ig, account, NOW)
    assert again.replied == 0 and len(ig.sent_dms) == 1  # одно сообщение, один ответ


def test_disclosure_can_be_turned_off(store: Store, account: IgAccount) -> None:
    dm.add_rule(store, account.id or 0, "", "Привет")
    dm.set_disclosure(store, "")
    ig = FakeInstagram()
    ig.conversations = [conv("m1", "u1", "что угодно")]
    dm.run_account(store, ig, account, NOW)
    assert ig.sent_dms == [("u1", "Привет")]


def test_window_own_message_old_and_before_enable(store: Store, account: IgAccount) -> None:
    dm.add_rule(store, account.id or 0, "", "Привет")
    ig = FakeInstagram()
    ig.conversations = [
        conv("m1", "u1", "давно", ago_h=30),  # окно 24 часа закрыто
        conv("m2", account.ig_user_id, "это мы"),  # своё сообщение
        conv("m3", "u3", "до включения", ago_h=6),  # раньше включения (5 часов назад)
        conv("m4", "u4", ""),  # без текста (реакция, стикер)
    ]
    res = dm.run_account(store, ig, account, NOW)
    assert res.replied == 0 and ig.sent_dms == [] and res.checked == 4


def test_no_rule_no_reply(store: Store, account: IgAccount) -> None:
    dm.add_rule(store, account.id or 0, "цена", "Цена такая")
    ig = FakeInstagram()
    ig.conversations = [conv("m1", "u1", "привет")]
    assert dm.run_account(store, ig, account, NOW).replied == 0


def test_human_path_notifies_owner(store: Store, account: IgAccount) -> None:
    ig = FakeInstagram()
    ig.conversations = [conv("m1", "u1", "Позовите человека")]
    seen: list[str] = []
    res = dm.run_account(store, ig, account, NOW, notify=seen.append)
    assert res.human == 1 and dm.HUMAN_REPLY in ig.sent_dms[0][1]
    assert "Позовите человека" in seen[0]


def test_human_rule_overrides_text(store: Store, account: IgAccount) -> None:
    dm.add_rule(store, account.id or 0, "жалоба", "Сейчас позову владельца", human=True)
    ig = FakeInstagram()
    ig.conversations = [conv("m1", "u1", "у меня жалоба")]
    seen: list[str] = []
    dm.run_account(store, ig, account, NOW, notify=seen.append)
    assert ig.sent_dms[0][1].startswith("Сейчас позову владельца") and seen


def test_send_failure_recorded_once_no_retry(store: Store, account: IgAccount) -> None:
    dm.add_rule(store, account.id or 0, "", "Привет")
    ig = FakeInstagram()
    ig.conversations = [conv("m1", "u1", "эй")]
    ig.fail["dm_send"] = IgError("window closed", 10)
    res = dm.run_account(store, ig, account, NOW)
    assert res.failed == 1 and res.replied == 0
    assert dm.run_account(store, ig, account, NOW).failed == 0 and ig.sent_dms == []
    assert dm.status(store, account.id or 0, NOW)["recent"][0]["status"] == "failed"


def test_hourly_limit(store: Store, account: IgAccount, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dm, "MAX_PER_HOUR", 5)
    dm.add_rule(store, account.id or 0, "", "Привет")
    ig = FakeInstagram()
    ig.conversations = [conv(f"m{i}", f"u{i}", "эй") for i in range(dm.MAX_PER_HOUR + 5)]
    res = dm.run_account(store, ig, account, NOW)
    assert res.replied == dm.MAX_PER_HOUR and "лимит" in res.notes[0]


def test_missing_permission_is_a_problem_not_a_crash(store: Store, account: IgAccount) -> None:
    class Denied(FakeInstagram):
        def dm_conversations(self, limit: int = 20) -> list[dict[str, Any]]:
            raise IgError("permission", 10)

    res = dm.run_account(store, Denied(), account, NOW)
    assert res.problem and "instagram_business_manage_messages" in res.problem
    assert dm.status(store, account.id or 0, NOW)["problem"] == res.problem
    with pytest.raises(IgAuthError):

        class Bad(FakeInstagram):
            def dm_conversations(self, limit: int = 20) -> list[dict[str, Any]]:
                raise IgAuthError("токен", 190)

        dm.run_account(store, Bad(), account, NOW)


def test_disabled_does_nothing(store: Store, account: IgAccount) -> None:
    dm.set_enabled(store, account.id or 0, False, NOW)
    ig = FakeInstagram()
    ig.conversations = [conv("m1", "u1", "эй")]
    assert dm.run_account(store, ig, account, NOW).checked == 0
    assert ig.calls == []


def test_rule_validation(store: Store, account: IgAccount) -> None:
    aid = account.id or 0
    with pytest.raises(ServiceError):
        dm.add_rule(store, aid, "x", "")
    with pytest.raises(ServiceError):
        dm.add_rule(store, aid, "x", "битая {a|}")
    dm.add_rule(store, aid, "", "по умолчанию")
    with pytest.raises(ServiceError):
        dm.add_rule(store, aid, "", "ещё один")
    with pytest.raises(ServiceError):
        dm.add_rule(store, aid, "", "человек", human=True)
    rule = dm.add_rule(store, aid, "Цена, ПРАЙС ", "ok")
    assert rule["keywords"] == ["цена", "прайс"]
    dm.remove_rule(store, aid, rule["id"])
    with pytest.raises(ServiceError):
        dm.remove_rule(store, aid, rule["id"])


def test_publisher_pass_runs_dm(store: Store, settings: Settings, account: IgAccount) -> None:
    dm.add_rule(store, account.id or 0, "", "Привет")
    ig = FakeInstagram(user_id=account.ig_user_id)
    ig.conversations = [conv("m1", "u1", "эй")]
    pub = Publisher(
        store=store,
        settings=settings,
        ig_factory=lambda a: ig,
        probe=lambda p: GOOD_PROBE,
        notify=lambda m: None,
        log=JobLog(settings.data_dir, name="publish.log"),
        sleep=lambda s: None,
    )
    pub.run(NOW)
    assert ig.sent_dms and ig.sent_dms[0][0] == "u1"


def test_failed_send_still_notifies_owner_and_no_duplicate(
    store: Store, account: IgAccount
) -> None:
    ig = FakeInstagram()
    ig.conversations = [conv("m1", "u1", "позовите человека")]
    ig.fail["dm_send"] = IgError("boom", 1)
    seen: list[str] = []
    res = dm.run_account(store, ig, account, NOW, notify=seen.append)
    assert res.failed == 1 and len(seen) == 1
    dm.run_account(store, ig, account, NOW, notify=seen.append)
    assert len(seen) == 1 and ig.sent_dms == []


def test_reserved_message_is_not_sent_twice(store: Store, account: IgAccount) -> None:
    dm.add_rule(store, account.id or 0, "", "Привет")
    # Другой процесс уже зарезервировал это сообщение (или упал после отправки).
    store.dm_reply_add(account.id or 0, "m1", "u1", None, "pending", "x", None, NOW)
    ig = FakeInstagram()
    ig.conversations = [conv("m1", "u1", "эй")]
    assert dm.run_account(store, ig, account, NOW).replied == 0 and ig.sent_dms == []


def test_naive_timestamp_is_treated_as_utc() -> None:
    assert dm._parse("2026-12-15T10:00:00").tzinfo is not None  # type: ignore[union-attr]


def _rule(words: list[str], human: bool = False) -> dict[str, Any]:
    return {"id": 1, "keywords": words, "reply": "ответ", "human": human}


@pytest.mark.parametrize(
    ("text", "hit"),
    [
        ("Какая цена?", True),
        ("ЦЕНА", True),
        ("цена, пожалуйста", True),
        ("в цене не уверен", False),
        ("ценам", False),
        ("молоцена", False),
        ("цена1", False),
    ],
)
def test_keyword_matches_whole_words(text: str, hit: bool) -> None:
    rule, human = dm.match([_rule(["цена"])], text)
    assert (rule is not None) is hit
    assert human is False


def test_keyword_phrase_and_yo() -> None:
    rules = [_rule(["как заказать", "ёлка"])]
    assert dm.match(rules, "Подскажите, как   заказать?")[0] is not None
    assert dm.match(rules, "Как мне заказать")[0] is None
    assert dm.match(rules, "елка")[0] is not None


def test_human_words_whole_and_inflected() -> None:
    assert dm.match([], "Позовите человека")[1] is True
    assert dm.match([], "нужен оператор")[1] is True
    assert dm.match([], "человечность")[1] is False
    assert dm.match([], "overhuman")[1] is False
