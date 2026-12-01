# control — учёт работы агентных сессий и страница для владельца

Диспетчер (одна сессия агента) ведёт здесь, что нужно от владельца, какие решения приняты, что делает каждая сессия,
сроки задач и их факт, отложенные дела, промахи и охраны от них. Владелец видит это на локальной странице
(127.0.0.1:8765) или на её изданной копии.

- `ctl.py` — единственный писатель состояния; каждая запись строго разбирается (`state_model.py`), неверная — отказ.
  Список команд: `python3 ctl.py --help`, по команде — `python3 ctl.py <команда> --help`.
- `server.py` — страница (`/`, `/api/owner`); `owner_data.py` — её данные; `index.html`, `owner-carbon.css`, `fonts/`
  (IBM Plex, лицензия OFL 1.1).
- `export_artifact.py` — копия страницы для публикации: данные, сводка изменений к прошлой публикации, проверка,
  что сводка покрывает все изменения.
- `settings.py` — настройки установки; `secret_scan.py` и `hooks/pre-commit` — не дают закоммитить секрет.
- `docs/protocol.md` — протокол сообщений сессий и диспетчера; `docs/lessons.md` — уроки из промахов и что их держит;
  `tools/seed-questions.sh` — постоянные вопросы к задачам.

## Поставить

Нужны Python 3.12+ и, для тестов, [uv](https://docs.astral.sh/uv/).

```sh
git clone <адрес> control && cd control
git config core.hooksPath hooks                       # проверка на секреты перед коммитом
mkdir -p ~/.config/control                            # здесь настройки и, по умолчанию, всё состояние
python3 ctl.py check                                  # создаст пустое состояние
tools/seed-questions.sh                               # постоянные вопросы; поправьте формулировки под себя
```

Страница как служба пользователя systemd:

```sh
sed "s#@DIR@#$PWD#" control.service > ~/.config/systemd/user/control.service
systemctl --user daemon-reload && systemctl --user enable --now control.service
```

## Настройки

`~/.config/control/settings.toml` (другое место — переменная `CONTROL_HOME`). Все ключи необязательны; незнакомый ключ
или неверный тип — отказ при запуске. Переменная окружения `CONTROL_<КЛЮЧ>` перекрывает файл.

```toml
state_dir = "~/control-state"           # состояние, журнал расхода, выгрузки; по умолчанию CONTROL_HOME
dispatcher_name = "dispatcher"          # заголовок сессии диспетчера: по нему находится её новая запись
dispatcher_log = "~/.claude/projects/<проект>/<сессия>.jsonl"   # запись сессии диспетчера
session_prefix = "myproj-"              # срезается с имён сессий на странице
product_repo = "~/src/product"          # где спрашивать о слитых работах и красных проверках
pr_watch = "tooling/scripts/pr_watch.py"  # наблюдатель работ в этом хранилище, если есть
vm_tool = "~/bin/vms"                   # `<vm_tool> list --json` — аренды общих машин
stand_vms = ["vm-a", "vm-b"]            # общие машины: «стенд свободен», когда ни одна не занята
gated = ["checkout"]                    # функции, которые сливаются только после одобренного владельцем отчёта
model_factors = { fable = 2.5 }         # во сколько раз быстрее модель тратит общий лимит; пересчёт: ctl.py usage-factor

[features]                              # функции, о которых пишутся отчёты: ключ = название для владельца
checkout = "Оформление заказа"
```

Пути по отдельности (`state`, `tracker`, `questions`, `digest`, `chronicle`, `usage_log`, `hamster_dir`,
`published_dir`, `memory_index`) по умолчанию лежат в `state_dir`.

## Начать

```sh
python3 ctl.py session worker --about "что делает" --where "что сейчас"     # карточка сессии
python3 ctl.py ask A-1 --from worker --what "вопрос владельцу" --action "что сделать" \
  --blocks "что стоит без ответа" --urgency blocking
python3 ctl.py ruling "его слова дословно" --about "о чём они и на какой вопрос" --area product
python3 ctl.py reconcile --start 09:00 && python3 ctl.py timing --start 09:00   # с какого времени вести сверку и сроки
python3 ctl.py checked                                                    # диспетчер посмотрел запросы и сессии
```

Сессии пишут в свою карточку сами (`session`, `task-step`, `milestone`), диспетчеру — только по `docs/protocol.md`.

## Тесты

```sh
uv run --no-project --with pytest python -m pytest -q tests
uvx basedpyright        # проверка типов кода программы (область — pyrightconfig.json); её же запускает tests/test_types.py
```

Код программы проверку типов проходит без ошибок; `tests/` и `tools/` в неё пока не входят.

Тесты не трогают ваше состояние: все пути уходят во временную папку со своими настройками. Тест
`tests/test_shareable.py` не даёт закоммитить пути этой машины; слова, которых не должно быть в хранилище (имена,
проекты), перечисляются по одному в строке в `~/.config/control/private-words.txt` — сам список в хранилище не попадает.
