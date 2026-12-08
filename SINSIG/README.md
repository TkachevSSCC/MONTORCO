# SINSIG

Отдельный клиент для подключения внешнего источника событий к платформе SIGMA.

## Настройка

Из корня проекта загрузите настройки API и пользовательского входа в текущий
Bash-сеанс:

```bash
source SINSIG/env.sh
```

Для нового Events API `env.sh` использует базовый адрес
`http://84.237.50.138:8967/api/v1` и включает режим запросов без заголовка
`Authorization`.

Файл `env.sh` содержит следующие параметры. Эти же значения клиент использует
по умолчанию, если переменные окружения не заданы:

```bash
export EVENTS_API='https://fwsigma.nsu.ru/api-gateway/events'
export KEYCLOAK_URL='https://fwsigma.nsu.ru/keycloak'
export REALM='sigma'
export USER_CLIENT_ID='sigma-frontend'
export REDIRECT_URI='http://localhost:3000/callback'
export TOKEN_URL="$KEYCLOAK_URL/realms/$REALM/protocol/openid-connect/token"
```

Запускайте Python из этого же терминала, чтобы он получил переменные окружения.
`REDIRECT_URI` должен быть разрешён в настройках клиента Keycloak;
`localhost` обозначает компьютер, на котором открыт браузер.

Для автоматической передачи событий дополнительно укажите параметры приложения
и зарегистрированного источника:

```bash
export APP_CLIENT_ID='app-...'
export APP_CLIENT_SECRET='...'
export SOURCE_ID='...'
export SOURCE_IP='213.171.24.185'
export SOURCE_DOMAIN='...'
```

Проект MONTORCO использует Events API без `Authorization` и отправляет данные
в источник `82a369a0-476d-4868-b3d1-997238f08711`. При переходе CO₂ выше
1400 ppm отправляется событие с ID, актуальным именем и размещением датчика,
значением и временем измерения. Payload содержит `event_type: co2_threshold_exceeded`,
`severity: warning`, `threshold: 1400`, `unit: ppm` и текст `message` с рекомендацией
проветрить помещение. Повторные высокие показания не создают новых событий:
после снижения до порога или ниже следующее превышение создаст новое событие.
Оповещение на сайте видно всё время превышения для датчика в сети.
При устойчивом росте CO₂ во время пары НГУ, если расчёт показывает достижение
1400 ppm до ближайшего перерыва, отправляется отдельное событие
`event_type: co2_threshold_predicted`. Оно отправляется один раз при появлении
прогноза и повторно только после исчезновения прогноза и его нового появления;
в payload передаются скорость роста, время до порога, расписание пары,
размещение и время измерения.
Для тестирования без расписания отправляется аналогичное событие
`event_type: co2_threshold_predicted_test`: оно использует тот же расчёт роста и
порог 1400 ppm, но проверяет только достижение порога в ближайшие 10 минут.
Текущие значения всех доступных датчиков можно отправить вручную:

```bash
curl -X POST http://127.0.0.1:8100/api/sigma/current
```

`APP_CLIENT_ID`, `APP_CLIENT_SECRET` и `SOURCE_ID` выдаются или создаются при регистрации приложения и источника согласно инструкции SIGMA. Не добавляйте секреты в файлы проекта и Git.

## Использование API

Клиент поддерживает пользовательский вход PKCE для регистрации ресурсов и
токен приложения для автоматической передачи событий.

```python
from SINSIG import SigmaClient

sigma = SigmaClient()

# Однократно: откройте url в браузере, затем передайте code из callback.
url, verifier, state = sigma.build_login_url()
print(url)
code = input("code: ")
sigma.exchange_user_code(code, verifier, state=state)

source = sigma.register_source(
    name="CO2 датчики",
    description="Показания внешних USB датчиков",
    ip="203.0.113.10",
    domain="экология",
    data_schema={
        "type": "object",
        "properties": {
            "description": {"type": "string"},
            "timestamp": {"type": "string", "format": "date-time"},
            "payload": {"type": "object"},
        },
        "required": ["description", "timestamp", "payload"],
    },
)
source_id = sigma.source_id_from_registration(source)
print(sigma.get_source(source_id))

# USER_ID выдаёт администратор. Секрет сохраните в Secret Store.
app = sigma.register_app(
    user_id="UUID-пользователя",
    name="CO2 модуль",
    description="Передача показаний датчиков",
    url="https://module.example.org",
)
print(app["client_id"], app["secret_key"])
```

Для рабочего модуля сохраните `app["client_id"]`, `app["secret_key"]` и
`source_id` в секретном хранилище, задайте их как `APP_CLIENT_ID`,
`APP_CLIENT_SECRET`, `SOURCE_ID`, а затем отправляйте показания:

```python
sigma = SigmaClient()
sigma.send_sensor_reading(
    sensor_id="датчик-001", co2=720, temperature=23.4,
    humidity=41.2,
)
events = sigma.list_events(limit=10)
```

Метод `send_event(description, payload, timestamp=None)` доступен для событий
с произвольным согласованным payload. `list_events` используется для проверки
приёма и результата обработки после подключения регламентов.
