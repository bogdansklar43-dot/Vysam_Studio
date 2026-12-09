# Vysam_Studio

Telegram-бот + сайт-магазин. Игра продаётся за Telegram Stars (XTR).

## Запуск
1. `pip install -r Requirements`
2. Заполните `.env` (BOT_TOKEN, ADMIN_ID, GAME_NAME, DEMO_URL, SUPPORT_USERNAME, PRICE_STARS).
3. `python Bot.py` — бот и сайт стартуют вместе на порту `PORT` (по умолчанию 8080).

## Сайт-магазин (index.html)
- Открывается по адресу вашего сервера (Render/Koyeb и т.п., нужен **https**).
- Впишите этот адрес в `.env` как `SHOP_URL=https://ваш-сервер` — в боте появится кнопка «🛍 Открыть магазин».
- BotFather → ваш бот → Bot Settings → Menu Button → тот же адрес: магазин откроется из меню чата.
- Внутри Telegram оплата идёт прямо на странице (Mini App → окно оплаты звёздами), ключ показывается сразу.
- Из обычного браузера страница ведёт в бота по ссылке `?start=buy_from_site` — звёздами можно платить только в Telegram.
- Если `index.html` лежит на другом хостинге, впишите адрес сервера в константу `API` в начале скрипта.
