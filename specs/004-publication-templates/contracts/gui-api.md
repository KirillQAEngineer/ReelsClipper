# Контракт: HTTP API окна, фича 004

Защита, формат ошибок и коды как в [контракте 003](../../003-desktop-gui/contracts/gui-api.md).

## Шаблоны

| Метод и путь | Тело | Ответ |
|---|---|---|
| `GET /api/templates` | | `{"account_key", "accounts": [{"key", "label", "templates": [TemplateView]}]}` |
| `GET /api/templates/<id>` | | `TemplateView` с полным телом и `warnings` |
| `POST /api/templates` | `{"name", "from": id?, ...тело}` | `201 TemplateView`; `422` с `field` при ошибке проверки |
| `PUT /api/templates/<id>` | тело целиком | `TemplateView` (версия +1); `422` |
| `POST /api/templates/<id>/copy` | `{"name"}` | `201 TemplateView` |
| `POST /api/templates/<id>/default` | | `TemplateView` |
| `DELETE /api/templates/<id>` | | `204`; `409` для основного |
| `GET /api/templates/samples` | | `[{"job_id", "clip", "title", "thumb"}]` до 30 последних клипов + `{"sample": true}` |
| `POST /api/templates/preview` | `{"template": тело, "job_id"?, "clip"?, "sample"?: bool, "cover_at_s"?: float}` | `{"caption", "hook", "counts": {"chars", "hashtags", "mentions"}, "problems": [..], "warnings": [..], "cover": "/preview/<hash>.jpg?t=…"}` |
| `GET /preview/<hash>.jpg` | | JPEG из кэша `data_dir/preview/`, `?t=<секрет>` |

`TemplateView`: `{"id", "account_key", "name", "version", "is_default",
"caption_formula", "hashtags", "hook_formula", "cover": CoverStyle, "jobs": int,
"warnings": [..], "broken": bool}`.

## Задачи

| Метод и путь | Тело | Ответ |
|---|---|---|
| `POST /api/jobs` | `+ "template_id": int?` | как в 003 |
| `POST /api/jobs/<id>/template` | `{"template_id": int?, "apply": bool}` | `202 {"worker"}` при `apply`, иначе `JobView` |
| `PUT /api/jobs/<id>/clips/<n>/caption` | `+ "publish": bool?`, `"hook": ""` допустим | как в 003; отметка без пересборки |
| `GET /api/jobs/<id>/clips/<n>/covers` | | `{"selected_at_s", "options": [CoverOption]}` |
| `POST /api/jobs/<id>/clips/<n>/cover` | `{"option": k}` или `{"at_s": float}` | `202 {"worker"}` (пересборка клипа) |
| `POST /api/jobs/<id>/clips/<n>/cover/preview` | `{"at_s": float}` | `{"cover": "/preview/<hash>.jpg?t=…"}` |
| `POST /api/jobs/<id>/queue` | `{"clips": [int]?}` | как в 003; только отмеченные или указанные |

`JobView` дополняется `template` (см. data-model) и у Reel полями `publish`,
`cover_at_s`, `cover_options: int`.

## Фильмы (US8)

| Метод и путь | Тело | Ответ |
|---|---|---|
| `POST /api/jobs` | `+ "content_type": "film"\|"other"` | как в 003 |
| `PUT /api/jobs/<id>/content` | `{"content_type"}` | `JobView` |
| `GET /api/jobs/<id>/film/search?q=` | | `[{"tmdb_id", "title", "original_title", "year", "thumb"}]`; `412`, если нет ключа |
| `PUT /api/jobs/<id>/film` | `{"tmdb_id"}` или `{"title", "year", "genres"}` | `FilmInfo` |
| `GET /api/jobs/<id>/posters` | | `{"selected", "posters": [PosterOption + "url", "cover"]}` (скачивает при первом вызове) |
| `POST /api/jobs/<id>/posters/file` | `{"name", "data": base64}` (JSON, до 15 МБ) | `201 PosterOption`; `422` для не картинки или < 600 px |
| `POST /api/jobs/<id>/poster` | `{"k"}` (один постер на все Reels задачи) | `202 {"worker"}` (пересборка) или `{"worker": null}`, если Reels ещё не готовы |
| `GET /api/tmdb` | | `{"configured": bool}` (ключ не возвращается) |
| `PUT /api/tmdb` / `DELETE /api/tmdb` | `{"key"}` | `{"configured"}`; ключ проверяется запросом к TMDB |
