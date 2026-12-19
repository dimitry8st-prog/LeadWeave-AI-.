# Локальный движок цепочек

Outreach использует ту же SQLite-базу, что и мини-MVP. Понадобится Python 3.10+.
Для примера создайте свежую локальную БД. Получатели обозначены синтетическими CRM ID.

```bash
python leadweave.py --db outreach-demo.sqlite3 import examples/toy-leads.csv
python leadweave.py --db outreach-demo.sqlite3 publish-list toys toy-001
python leadweave.py --db outreach-demo.sqlite3 create-draft toys 1 "Подборка настольных игр"
python outreach.py --db outreach-demo.sqlite3 approve 1 "Удобно посмотреть подборку?" "Подскажите, актуально ли вернуться к предложению?"
python outreach.py --db outreach-demo.sqlite3 start 1 --at 2026-12-19T10:00:00+03:00
python outreach.py --db outreach-demo.sqlite3 tick --at 2026-12-19T10:00:00+03:00
python outreach.py --db outreach-demo.sqlite3 stop 1 toy-001 demo-reply-1 replied
python outreach.py --db outreach-demo.sqlite3 tick --at 2026-12-29T10:00:00+03:00
python outreach.py --db outreach-demo.sqlite3 status 1
python -m unittest discover -s tests -v
```

Первое касание получает состояние `accepted` в локальном имитаторе. После ответа
два будущих шага получают `cancelled`. Таблица `outreach_local_mail` служит квитанцией
симулятора. В этом сценарии используется имитатор. Отдельно доступен [локальный SMTP-пилот](local-smtp-pilot.md).

- Команда `approve` фиксирует первый текст из черновика и два явно указанных общих повторных касания.
- `start` отдельно запускает цепочку с шагами 0, 5 и 10 суток по 24 часа от указанного момента. Метки нормализуются в UTC. Локальные рабочие окна, переходы DST и календарные переносы для следующих этапов.
- `tick` обрабатывает ограниченное число созревших шагов. Для демонстрации время задаёт оператор.
- `stop` принимает уникальный ID тестового события. Повтор с совпадающими данными безопасен. `do_not_contact` запрещает последующие шаги этого CRM ID во всех кампаниях одного локального контура.
- `reconcile DRAFT_ID CRM_ID STEP` вызывается для прерванной попытки после остановки соответствующего воркера. При наличии локальной квитанции восстановит `accepted`, иначе оставит `outcome_unknown` для разбора. Следующие шаги ждут разрешения предыдущего.

Дальше нужны согласованный тестовый провайдер, интерфейс утверждения, подлинные входящие с привязкой к диалогу, уведомления и адаптеры остальных каналов. Прототип проверяет переходы состояния. Проверка внешней доставки проводится на согласованном стенде.
