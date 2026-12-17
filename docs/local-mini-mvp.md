# Локальный мини-MVP LeadWeave

Проверяем путь от синтетической выгрузки до сохранённого черновика. Для запуска нужны Python 3.10+ и его стандартная библиотека. Команды выполнять из корня репозитория.

```bash
python leadweave.py --db demo.sqlite3 import examples/toy-leads.csv
python leadweave.py --db demo.sqlite3 review --segment toys
python leadweave.py --db demo.sqlite3 publish-list toys toy-001 toy-002
python leadweave.py --db demo.sqlite3 create-draft toys 1 "Показать подборку настольных игр"
python leadweave.py --db demo.sqlite3 show-draft 1
python leadweave.py --db demo.sqlite3 publish-list toys toy-002
python leadweave.py --db demo.sqlite3 show-draft 1
python -m unittest discover -s tests -v
```

Команды с номерами версий и черновика рассчитаны на свежую базу. После публикации второй версии первый черновик по-прежнему связан с первой. Выбор ID при публикации списка соответствует ручной ревизии аудитории.

CSV содержит `crm_id`, `company`, `segment`, `fact`, `source`. Первые три поля обязательны. Повторный импорт обновляет текущую выборку по стабильному ID. Точные дубли внутри CSV учитываются один раз, противоречивые строки с одним ID блокируют всю загрузку. Перед использованием реальной выгрузки нужно отобразить её поля на этот формат.

Черновик собирается детерминированным шаблоном. Факт включается только вместе с указанным источником. Источники проверяет менеджер на этапе ревизии. База SQLite обслуживает один локальный рабочий контур. Интеграция с GetBiz CRM, генерация моделью и отправка относятся к следующим этапам.
