# Исполнительная среда RSS

Инвентаризация от 3 декабря 2026 года по состоянию после [PR #26](https://github.com/lehater/rss/pull/26). [GitHub Project #7](https://github.com/users/lehater/projects/7) — закрытый для публичного доступа пользовательский проект RSS, связанный с `lehater/rss`. Назначение Project, Issues и PR определено в [правилах репозитория](../repository.md#источники-истины). Этот документ описывает конфигурацию и границы проверки.

## Поля Project

Типы приведены по API GitHub. Для встроенных полей значения поступают из соответствующих сущностей GitHub или вычисляются платформой.

| Поле | Тип | Значения или источник |
| --- | --- | --- |
| Title | `TITLE` | Заголовок |
| Assignees | `ASSIGNEES` | Назначенные исполнители |
| Status | `SINGLE_SELECT` | `Todo`, `In Progress`, `Done` |
| Labels | `LABELS` | Метки репозитория |
| Linked pull requests | `LINKED_PULL_REQUESTS` | Связанные PR |
| Milestone | `MILESTONE` | Веха репозитория |
| Repository | `REPOSITORY` | Репозиторий элемента |
| Type | `ISSUE_TYPE` | Тип Issue, если доступен |
| Reviewers | `REVIEWERS` | Ревьюеры PR |
| Parent issue | `PARENT_ISSUE` | Родительская Issue |
| Sub-issues progress | `SUB_ISSUES_PROGRESS` | Вычисляемый прогресс подзадач |
| Created | `CREATED` | Дата создания |
| Updated | `UPDATED` | Дата обновления |
| Closed | `CLOSED` | Дата закрытия |
| Priority | `SINGLE_SELECT` | `Urgent`, `High`, `Medium`, `Low` |
| Reasoning | `SINGLE_SELECT` | `Low`, `Medium`, `High` |

REST возвращает `Type`, а GraphQL возвращает `Created`, `Updated` и `Closed`. У общих полей совпадают идентификаторы. В REST у вариантов Priority и Reasoning есть названия и пустые описания. Для тех же полей GraphQL возвращает пустые списки вариантов, в том числе при запросе поля по имени. JSON команды `gh project field-list` также опускает эти варианты. При проверке допустимых значений использовать REST и сверять расхождения с настройками Project. [GitHub REST API для полей Project](https://docs.github.com/en/rest/projects/fields?apiVersion=2026-03-10#list-project-fields-for-user).

## Представление

Единственное сохранённое представление, `View 1`, имеет формат таблицы и группировку по `Status`. Сохранённый фильтр пуст, дополнительная группировка и сортировка отсутствуют. Порядок видимых колонок по `configuration.visibleFields` — Title, Priority, Reasoning, Status, Linked pull requests, Assignees, Sub-issues progress. [Представление Project](https://github.com/users/lehater/projects/7/views/1), [схема GraphQL](https://docs.github.com/en/graphql/reference/projects#projectv2viewconfiguration).

## Автоматизация

Снимок на 3 декабря 2026 года: исходные шесть включённых workflows подтверждены GraphQL, их условия и целевые значения — предоставленными владельцем скриншотами GitHub UI. Владелец затем подтвердил отключение Auto-close issue и автоматического закрытия связанных Issues при merge в настройках репозитория. Остальные настройки сохраняются по согласованному решению. Итоговое состояние двух изменённых настроек зафиксировано по подтверждению владельца, без повторного чтения UI/API.

| Workflow | Условие и действие по UI | Итоговое состояние |
| --- | --- | --- |
| Auto-add sub-issues to project | Элемент имеет sub-issues → добавить подзадачи в Project | On |
| Auto-close issue | Status обновлён на Done → закрыть Issue | Off (было On) |
| Item added to project | Добавлена Issue или PR → Status: Todo | On |
| Item closed | Закрыта Issue или PR → Status: Done | On |
| Pull request linked to issue | PR связан с Issue → Status: In Progress | On |
| Pull request merged | PR слит → Status: Done; использовать как состояние PR, не как свидетельство приёмки связанной Issue | On |
| Auto-add to project | Новая/обновлённая карточка RSS соответствует фильтру `is:issue,pr is:open label:bug` → добавить | Off |
| Auto-archive items | `is:issue is:closed updated:<@today-2w` → архивировать | Off |
| Code changes requested | PR получил запрос изменений → Status: In Progress | Off |
| Code review approved | PR одобрен → Status: In Progress | Off |
| Item reopened | Issue или PR переоткрыта → Status: In Progress | Off |
| Sync with issue status | Отдельная настройка синхронизации | Off по индикатору списка UI |

В репозитории отключена настройка автоматического закрытия Issues при слиянии связанных PR (`Auto-close issues with merged linked pull requests`, подтверждение владельца). Это отдельный механизм GitHub, не workflow Project. Не полагаться на merge PR как на приёмку результата Issue. Фактическое срабатывание правил и их взаимодействие после изменений не проверялись экспериментально.

В принятой ветке RSS нет GitHub Actions workflows, и REST-реестр Actions репозитория пуст на дату исходной проверки. [Workflows Project](https://github.com/users/lehater/projects/7/workflows), [встроенная автоматизация GitHub](https://docs.github.com/en/issues/planning-and-tracking-with-projects/automating-your-project/using-the-built-in-automations), [схема ProjectV2Workflow](https://docs.github.com/en/graphql/reference/projects#projectv2workflow).

## GitHub CLI

- На `gh 2.46.0` проверено чтение Project через `gh project view 7 --owner lehater --format json`, схемы полей через `gh project field-list 7 --owner lehater --format json` и доступность чтения карточек через `gh project item-list`. У этой версии `item-list` отсутствует флаг `--query`.
- `gh api users/lehater/projectsV2/7/fields --paginate` читает типы и варианты полей. `gh api graphql` читает представления, их фильтры, группировки и видимые поля, а также перечень workflows и признак включения. Для частного пользовательского Project нужен авторизованный доступ. REST-маршрут полей пользовательского Project не поддерживает пользовательские токены и токены установок GitHub Apps, а также fine-grained PAT. [GitHub CLI](https://cli.github.com/manual/gh_project), [GitHub REST API](https://docs.github.com/en/rest/projects/fields?apiVersion=2026-03-10#list-project-fields-for-user).
- Штатные команды позволяют добавлять, архивировать и удалять карточки, а также менять и очищать значения редактируемых полей. Для `item-edit` в проверенной версии нужны идентификаторы карточки, Project и поля, а при установке значения single select также идентификатор варианта. `field-create` принимает варианты при создании поля. Для редактирования схемы существующего поля и сохранённых представлений отдельных команд `gh project` нет. [Справочник item-edit](https://cli.github.com/manual/gh_project_item-edit), [справочник field-create](https://cli.github.com/manual/gh_project_field-create).
- В публичной схеме GraphQL доступны `updateProjectV2Field` для вариантов существующего поля и `updateProjectV2View` для имени, формата, фильтра и видимых колонок. В проверенном входном типе изменения представления нет группировки. Настройку группировки, условий встроенных workflows и переключателя синхронизации следует проверять в UI. Возможности записи определены по справке и схеме API, операции записи в Project при инвентаризации не выполнялись. [Схема GraphQL](https://docs.github.com/en/graphql/reference/projects).

## Соответствие Harness

- Одна таблица и три статуса поддерживают общую очередь продукта и Harness. Горизонты Now / Next / Later используются в [продуктовом планировании](product-management.md#product--release-planning). Готовность и блокировки проверяются по [методике управления работами](coordination.md#project--delivery-management) и [зависимостям Issues](../repository.md#зависимости-задач). `Todo` может включать кандидатов и готовые работы, а `In Progress` охватывает начатую работу с открытой блокировкой или ожиданием ревью.
- Priority пригоден для выражения согласованной значимости работы. Границы между уровнями и назначение Reasoning методикой не определены. При повторяющихся разночтениях стоит согласовать трактовку уровней и отдельно решить, используется ли Reasoning для планирования или выбора настроек агента.
- Согласованная конфигурация устраняет два известных автоматических маршрута закрытия Issue без отдельной приёмки: Auto-close issue и закрытие при merge связанного PR. Порядок завершения — по [контрольным точкам и приёмке](coordination.md#контрольные-точки-и-приёмка). После закрытия Issue проверить переход карточки в Done. При переоткрытии или добавлении уже закрытой Issue проверить и при необходимости явно исправить Status (Item reopened выключен, Item added устанавливает Todo). Статус связанного PR не заменяет состояние Issue. При расхождении фактического поведения с ожидаемым зафиксировать его и согласовать коррекцию.

## Локальная среда и Docker

PR #26 изменил только документацию. В принятом `main` на дату проверки нет Dockerfile, Compose, devcontainer и конфигурации GitHub Actions. В доступной локальной среде Docker CLI и Compose отвечали, демон был доступен. В текущем Docker-контексте проверены и остановленные экземпляры. Совпадений по имени Compose-проекта или контейнера, пути конфигурации внутри каталога RSS и меткам Compose, devcontainer для текущего worktree или источника репозитория не найдено. Связанные с RSS изменения исполнительной среды в проверенной области не подтверждены. Требования к локальному запуску появятся вместе с работающим срезом согласно [README](../../README.md).
