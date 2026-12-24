<!--
Мөр бүрийг бөглөнө үү. «Тийм» гэсэн хариулт бүрт яагаад гэдгийг нэг өгүүлбэрээр бичнэ.
Fill in every line. For every "Тийм" (yes) add one sentence on why.
-->

## Юу өөрчлөгдөв / What changed

-

## Таван асуулт / Five questions — Тийм / Үгүй (yes / no)

1. Энэ PR аль нэг и-мэйл эсвэл анхааруулгыг зогсоох уу? / Does it stop any e-mail or alert?
   Хариулт:
2. Зарлаагүй орох цэгийг график дээр харуулах уу? / Does the chart show an entry that was not announced?
   Хариулт:
3. Таамгийг бүртгэлгүйгээр нь харуулах уу? / Does it show a forecast without its record?
   Хариулт:
4. `.env.example` доторх анхдагч (default) утгыг өөрчлөх үү? / Does it change a default in `.env.example`?
   Хариулт:
5. Аль нэг `assert`-ийг устгах эсвэл эсрэгээр нь эргүүлэх үү? / Does it remove or invert an `assert`?
   Хариулт:
   <!-- Тийм бол тестэд «# Changed on purpose (...)» тэмдэглэл үлдээнэ. If yes, leave a "# Changed on purpose (...)" note in the test. -->

## Тест ба урьдчилсан бүртгэл / Tests and pre-registration

- [ ] Тестүүдийг ажиллуулсан / Tests run: `python -m pytest -q -n auto` → ... passed, ... skipped
- [ ] `backend/app/core/` өөрчлөгдсөн бол: `data/binance_XAUUSDT_M15_history.csv` файлтай PC дээр ажиллуулсан, энэ файл байхгүйгээс болж алгассан тест 0 (CI-д энэ файл байхгүй, тэдгээр тестийг алгасдаг) / If `backend/app/core/` changed: run on a PC that has `data/binance_XAUUSDT_M15_history.csv`, with no test skipped for that file (CI does not have it and skips those tests, 10 since 2026-12-25; the command is in CLAUDE.md, "Pull requests")
- [ ] CI-ийн `pytest` шалгалт ногоон / The CI check `pytest` is green
- Урьдчилан бүртгэсэн файлыг өөрчлөх үү: `docs/prereg/` доторх файл, эсвэл `docs/prereg/*.sha256`-д нэр нь бичигдсэн код (жишээ нь `backend/app/core/e1rule.py`)? / Does it touch a pre-registered file (in `docs/prereg/`, or code named in a `docs/prereg/*.sha256` file)?
  Хариулт:
