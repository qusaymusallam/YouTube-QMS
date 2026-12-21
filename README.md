<p align="center">
  <img src="%D8%B4%D8%B9%D8%A7%D8%B1%20QM.png" alt="QM Logo" width="220">
</p>

<h1 align="center">YouTube QMS</h1>

<p align="center"><strong>Developer by: Qusayy Musallam</strong></p>

## ⬇️ التنزيل المباشر

ثبّت **MicroG QMS أولاً** (لازم لتسجيل الدخول بحسابك)، وبعدين ثبّت YouTube QMS:

1. [تنزيل MicroG QMS 7.6.2](https://github.com/qusaymusallam/YouTube-QMS/releases/download/v21.35.448-qms/MicroG_QMS_7.6.2.apk) — ثبّته أولاً
2. [تنزيل YouTube QMS 21.35.448 — نسخة التلفون (أندرويد 10+)](https://github.com/qusaymusallam/YouTube-QMS/releases/download/v21.35.448-qms/YouTube-QMS-21.35.448.apk)
3. [تنزيل YouTube QMS 21.16.256 — نسخة السيارة x86_64 (أندرويد 9)](https://github.com/qusaymusallam/YouTube-QMS/releases/download/v21.35.448-qms/YouTube_QMS_v21.16.256.apk)
4. [تنزيل YouTube QMS 20.26.46 — نسخة السيارة x86_64 (أندرويد 8 و9)](https://github.com/qusaymusallam/YouTube-QMS/releases/download/v21.35.448-qms/YouTube.QMS_v20.26.46.apk)

اسم حزمة التطبيق (Package): `app.qms.android.youtube`

أو شوف كل الإصدارات من صفحة [Releases](https://github.com/qusaymusallam/YouTube-QMS/releases).

يوتيوب **QMS** — نسخة يوتيوب معدّلة بهوية **QM** الكاملة، ومنشئ آلي
(Builder) بيبنيها بأمر واحد: بدون إعلانات، تشغيل بالخلفية، وكل
مزايا يوتيوب بريميوم تقريباً، وبدون روت.

> ملاحظة: التطبيق الجاهز موجود بقسم **Releases** فوق. والمستودع
> يحتوي كمان على **المنشئ (Builder)** اللي بيعدّل نسخة يوتيوب
> الرسمية على جهازك محلياً إذا بدك تبني نسختك بنفسك.

## المزايا ✨

- 🚫 **حجب الإعلانات** — إعلانات الفيديو وإعلانات بريميوم
- 🎧 **تشغيل بالخلفية** وصورة داخل صورة
- ⏭️ **SponsorBlock** — تخطي المقاطع الدعائية داخل الفيديو
- 👎 **Return YouTube Dislike** — إظهار عدد عدم الإعجاب
- ⬇️ تنزيل فيديوهات وصوتيات
- 🎛️ تحكم بالجودة والسرعة، إخفاء الشورتس، ثيم داكن، وتعديلات
  كثيرة على الواجهة والمشغّل (أكثر من 130 تعديل)
- 🎨 **هوية QM كاملة**: أيقونة QM المعدنية، شعار
  **YouTube QM Premium**، صفحة About باسم QMS وبشعار QM،
  وبدون أي روابط أو أسماء خارجية ظاهرة
- 🔐 توقيع **QMS** (`CN=QMS`)، وخيار قفل صفحة About بكلمة مرور

## النسخ المدعومة

| النسخة | الجهاز | النظام |
| --- | --- | --- |
| نسخة التلفون | arm64-v8a + armeabi-v7a (ملف واحد universal) | أندرويد 10+ |
| نسخة السيارة (`--car`) | شاشات سيارات إنتل x86_64 مثل نيتا U | أندرويد 9 |

## كيف تبنيها 🛠️

المنشئ بينزّل كل شي لحاله (Java 21 إذا لزم، أدوات التعديل، نسخة
يوتيوب الرسمية بعد التحقق من توقيع Google، وMicroG QMS):

```sh
./build.sh            # Linux / macOS
.\build.ps1           # Windows PowerShell
python3 build.py      # أي نظام فيه Python 3.9+
```

الناتج بيطلع بمجلد `release/`:

- `YouTube-QMS-<version>-universal.apk` — التطبيق الجاهز
- `MicroG QMS-<version>-universal.apk` — **ثبّته أول**، لأنه تسجيل
  الدخول بحساب Google بيصير من خلاله (MicroG QMS / GmsCore) بدل
  خدمات Google Play، وبدون روت

لنسخة السيارة:

```sh
python3 build.py --car
```

خيارات إضافية: `python3 build.py --help`

## ملاحظات مهمة ⚠️

- أول بناء بينزّل حوالي 450 ميغا؛ البناءات اللي بعدها بتستخدم
  الكاش (`.cache/`).
- أول بناء بينشئ ملف توقيع `qms-signing.keystore` جنب المنشئ،
  وكل بناء بعده بيستخدمه نفسه عشان التحديث يتثبت فوق النسخة
  القديمة. **احتفظ فيه وبكلمة مروره ولا تشاركهم أبداً** — هم
  مستثنيين من هذا المستودع أصلاً (`.gitignore`).
- التعديل بيصير محلياً على جهازك من نسخة يوتيوب رسمية موقّعة من
  Google. للاستخدام الشخصي فقط.
- التعديلات (Patches) من مشروع QMS ومرخّصة GPL-3.0؛ هذا المنشئ أتمتة حول أدوات QMS مع هوية QMS الخاصة.

---

**Developer by: Qusayy Musallam** ©
