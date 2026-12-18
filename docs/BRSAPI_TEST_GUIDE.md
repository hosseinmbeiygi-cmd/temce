# ============================================
#  راهنمای تست دستی BrsApi
# ============================================

## ۱. تست سریع با cURL

### تست اتصال
```bash
curl -s "https://Api.BrsApi.ir/Market/Commodity.php?key=YOUR_BRSAPI_API_KEY" | python -m json.tool
```

### دریافت کامودیتی‌ها
```bash
curl -s "https://Api.BrsApi.ir/Market/Commodity.php?key=YOUR_BRSAPI_API_KEY" > commodity.json
```

### دریافت ارزهای دیجیتال
```bash
curl -s "https://Api.BrsApi.ir/Market/Cryptocurrency.php?key=YOUR_BRSAPI_API_KEY" > crypto.json
```

### دریافت طلا و سکه
```bash
curl -s "https://Api.BrsApi.ir/Market/Coin.php?key=YOUR_BRSAPI_API_KEY" > gold.json
```

### دریافت نرخ ارز
```bash
curl -s "https://Api.BrsApi.ir/Market/Currency.php?key=YOUR_BRSAPI_API_KEY" > currency.json
```

---

## ۲. استفاده از اسکریپت پایتون

### نصب پیش‌نیازها
```bash
pip install httpx python-dotenv psycopg2-binary
```

### اجرای اسکریپت
```bash
# از ریشه مخزن اجرا شود؛ کلید و دیتابیس واقعی لازم است
python tests/test_brsapi_manual.py --test

# نمایش لیست API ها
python tests/test_brsapi_manual.py --list

# دریافت یک بخش خاص
python tests/test_brsapi_manual.py --section commodity
python tests/test_brsapi_manual.py --section crypto
python tests/test_brsapi_manual.py --section gold_coin
python tests/test_brsapi_manual.py --section gold_currency_pro
python tests/test_brsapi_manual.py --section currency

# دریافت تمام داده‌ها
python tests/test_brsapi_manual.py --all
```

---

## ۳. استفاده از فایل BAT (ویندوز)

```bash
# اجرای فایل
test_brsapi.bat

# سپس عدد مورد نظر را انتخاب کنید:
# 1 = تست اتصال
# 2 = کامودیتی‌ها
# 3 = ارزهای دیجیتال
# 4 = طلا و سکه
# 5 = نرخ ارز
# 6 = تمام داده‌ها
```

---

## ۴. API Endpoints موجود

| نام | آدرس |
|-----|------|
| کامودیتی‌ها | `/Market/Commodity.php` |
| ارزهای دیجیتال | `/Market/Cryptocurrency.php` |
| طلا و سکه | `/Market/Coin.php` |
| نرخ ارز | `/Market/Currency.php` |
| تاریخچه طلا/ارز | `/Market/Gold_Currency_Pro.php?history=1` یا `history=2` |
| تمام نمادها | `/Tsetmc/AllSymbols.php` |
| شاخص‌ها | `/Tsetmc/Index.php` |

---

## ۵. ذخیره در پایگاه داده

اسکریپت `tests/test_brsapi_manual.py` با parser و مدل ORM فعلی داده را در
دیتابیس درج می‌کند. اجرای `--all` فقط پس از تنظیم کلید، URL دیتابیس و اجازهٔ
صریح برای دریافت زنده انجام شود؛ این دستور تست آفلاین نیست.

- `brsapi_commodity_prices` - کامودیتی‌ها
- `brsapi_crypto_prices` - ارزهای دیجیتال
- `brsapi_gold_coin_prices` - طلا و سکه (نام واقعی مدل را با `--list` بررسی کنید)
- `brsapi_currency_prices` - نرخ ارز (نام واقعی مدل را با `--list` بررسی کنید)

دو endpoint قدیمی `Gold24h.php` و `Currency24h.php` در رجیستری فعلی استفاده
نمی‌شوند و طبق قرارداد فعلی 404 هستند؛ برای تاریخچه از `Gold_Currency_Pro`
استفاده کنید.

برای مشاهده داده‌های ذخیره شده:
```sql
SELECT * FROM brsapi_commodity_prices ORDER BY created_at DESC LIMIT 10;
SELECT * FROM brsapi_crypto_prices ORDER BY created_at DESC LIMIT 10;
SELECT * FROM brsapi_gold_coin_prices ORDER BY created_at DESC LIMIT 10;
SELECT * FROM brsapi_currency_prices ORDER BY created_at DESC LIMIT 10;
```

---

## ۶. عیب‌یابی مشکل عدم دریافت داده

### ۱. بررسی اتصال اینترنت
```bash
ping Api.BrsApi.ir
```

### ۲. بررسی API Key
مطمئن شوید API Key در فایل `.env` صحیح است:
```
BRSAPI_API_KEY=YOUR_BRSAPI_API_KEY
```

### ۳. بررسی پاسخ API
```bash
curl -v "https://Api.BrsApi.ir/Market/Commodity.php?key=YOUR_BRSAPI_API_KEY"
```

### ۴. بررسی خطاهای رایج
- `HTTP 429`: محدودیت تعداد درخواست‌ها - صبر کنید
- `HTTP 403`: API Key نامعتبر
- `HTTP 500`: خطای سرور BrsApi

---

## ۷. نکات مهم

1. **رعایت محدودیت‌ها**: بیش از ۳۰ درخواست در دقیقه ارسال نکنید
2. **User-Agent**: حتماً هدر User-Agent ارسال کنید
3. **ذخیره‌سازی**: داده‌ها را در فایل JSON ذخیره کنید تا درخواست تکراری ندهید
4. **تاخیر**: بین درخواست‌ها حداقل ۱ ثانیه تاخیر بگذارید
