# Приёмка фичи 002: публикация Reels в Instagram

**Статус**: отложена. Не пройдена и не подтверждена.
**Решение**: владелец 30.11.2026 отложил приёмку на своём ПК до готового графического
интерфейса (будущая фича) и считает этап разработки фичи 002 законченным.

## Что сделано и проверено автоматически

- Код US1–US3 и Polish (T001–T050) в `main`: PR #32, #34, #36, #38, CI зелёный.
- Публикация проверена только с фейковым Instagram и `httpx.MockTransport`; боевой
  публикации в настоящий аккаунт ещё не было.

## Что проверить при приёмке (T051, по [quickstart.md](../quickstart.md))

- [ ] Приложение Meta: тип Business, Instagram API with Instagram login, владелец добавлен тестером
- [ ] `reelsclipper ig login` и `ig status` (токен вводится скрыто, в чат не передаётся)
- [ ] `reelsclipper stage prepare <задача 001>`: субтитры, хук, обложка, описание
- [ ] `reelsclipper queue add last`, `queue now <№>`: Reel вышел, ссылка в отчёте
- [ ] `REELSCLIPPER_IG_REAL=1 uv run pytest -m instagram -s` на ПК владельца
- [ ] `reelsclipper scheduler install`, `scheduler status`: проход каждые 5 минут
- [ ] Догон: ПК выключен на время слота, после включения Reel выходит
