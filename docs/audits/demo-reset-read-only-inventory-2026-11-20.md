# جرد قراءة فقط قبل إعادة ضبط بيانات المختبر/الـstaging

**تاريخ الجرد:** 20 نوفمبر 2026  
**الغرض:** حصر المرشحين المحتملين لتنظيف بيانات العرض/الاختبار قبل مراجعة المالك.  
**حدود التنفيذ:** قراءة فقط. لم تُحذف أو تُعدّل أو تُصفّر أو تُوقف أو تُنشأ أي قاعدة بيانات أو حاوية أو وحدة تخزين أو ملف. لم تُشغّل اختبارات، ولم تُقرأ محتويات ملفات البيئة أو بيانات العملاء.

## خلاصة تحديد البيئات

- **المختبر مؤكد:** مشروع Docker `restaurant-clean` على المنفذ `8600`، ويستخدم [compose.restaurant.yaml](../../compose.restaurant.yaml). وصف المختبر مثبت كذلك في [دليل بيئة UAT](../specs/pos-cashier-cycle/POS-CYCLE-05-RUNTIME-AND-MANUAL-UAT.md) و[تقرير UAT](cp-uat-01-report.md).
- **staging غير محدد من الأدلة الحالية.** المشروع الحي على المنفذ `8500` اسمه `restaurant-test`، وتصفه وثائق المشروع بأنه المكدس الأصلي للاختبار، لا staging. ملف [compose.restaurant-review.yaml](../../compose.restaurant-review.yaml) يعرّف بيئة Review متوقعة، لكن لا توجد حاويات أو وحدات Docker مقابلة لها حاليًا.
- توجد مكدسات Docker متوقفة وأحجام بيانات دائمة لمشاريع أخرى. لم يمكن إثبات أيّها هو staging؛ لذلك سُجلت كبيانات غير معروفة ومحفوظة.

## 1. قواعد البيانات والسجلات

### المختبر المؤكد: `restaurant-clean`

خدمة قاعدة البيانات `restaurant-clean-db-1` تعمل على PostgreSQL. اسم قاعدة البيانات من إعداد التطبيق هو `restaurant_test`، ووحدة البيانات الدائمة هي `restaurant-clean_restaurant_test_pgdata`.

| النموذج/السجلات | العدد والمعرّفات | الدلالة |
|---|---:|---|
| شركات أو فروع عليها علامة Demo | 0 | لا شركة أو فرع موسوم Demo |
| منتجات/فئات عليها بادئة Demo (`DEMO-` أو `DEMO -`) | 0 | لا منتجات أو فئات Demo معلّمة بهذه البادئات |
| `sales.SalesInvoice` بلا طلب مطعم مرتبط | 0 | لا فواتير Retail قديمة وفق علاقة `restaurant_order` |
| `sales.SalesReturn`, `sales.SalesReturnItem`, `sales.SalesVoidItem` | 0 | لا سجلات Retail قديمة في هذه النماذج |
| فواتير مرتبطة بطلب مطعم / `sales.SalesItem` | 32، الفواتير 1–32 / 110 بندًا | سجلات مطعم، غير موسومة Demo |
| `restaurant.RestaurantOrder` | 35؛ المعرّفات 1–28 و61–67 | ليست مصنفة في قاعدة البيانات كبيانات Demo |
| مرتجعات المطعم / بنود المرتجع | 3 (المعرّفات 1–3) / 4 (1–4) | سجلات تشغيلية ومالية |
| إلغاءات بنود المطعم | 9 (1–9) | سجلات تشغيلية |
| `finance.TillSession` | 18؛ المعرّفات 1–16، 49، 50 | جلسات صندوق؛ الجلسة 49 ما زالت مفتوحة |
| `finance.EndOfDay` | 9؛ المعرّفات 1–9 | سجلات إقفال يوم |
| `restaurant.AuditLog` | 365 | سجلات تدقيق |

**علامات UAT الصريحة التي تستلزم مراجعة المالك، لا الحذف التلقائي:**

- `RestaurantTable id=16` باسم `UAT-CP01`.
- الطلبان 65 و66 مرتبطان بالفاتورتين 31 و32.
- الطلب 67 (`ORD-261118-9B290B60`) ما زال بحالة مفتوحة وغير مدفوعة، ومرتبط بجلسة الصندوق 49 المفتوحة.

لذلك لا تُدرج هذه السجلات أو علاقاتها في قائمة الحذف الآن. الطلب المفتوح وجلسة الصندوق المفتوحة عائقان واضحان أمام أي إعادة ضبط.

### مرشح 8500: `restaurant-test` — staging غير مؤكد

الحاويتان `restaurant-test-db-1` و`restaurant-test-web-1` تعملان. اسم قاعدة البيانات `restaurant_test`، ووحدة PostgreSQL هي `restaurant-test_restaurant_test_pgdata`.

| النموذج/السجلات | العدد والمعرّفات | الدلالة |
|---|---:|---|
| شركات/فروع/منتجات عليها علامة Demo | 0 | لا توجد علامة Demo صريحة |
| `sales.SalesInvoice` بلا طلب مطعم مرتبط | 0 | لا فواتير Retail قديمة وفق العلاقة |
| فواتير مرتبطة بطلب مطعم / `sales.SalesItem` | 16 (الفواتير 8–23) / 26 بندًا | سجلات مطعم غير موسومة Demo |
| `restaurant.RestaurantOrder` / بنود الطلب | 20 (المعرّفات 7–26) / 32 بندًا | لا دليل كافٍ لتصنيفها كبيانات Demo |
| مرتجعات المطعم / بنودها | 2 (المعرّفان 1–2) / 5 (1–5) | سجلات تشغيلية |
| إلغاءات بنود المطعم / سجلات التدقيق | 4 (1–4) / 15 | سجلات تشغيلية وتدقيقية |
| جلسات الصندوق / إقفالات اليوم | 0 / 0 | لا توجد سجلات لهذين النموذجين في هذه القاعدة |

مخطط التطبيق على 8500 يختلف عن مخطط المختبر؛ لا يظهر فيه حقل `till_session` على `RestaurantOrder`. لا يُعامل هذا المشروع على أنه staging دون تأكيد المالك.

### Review ومكدسات غير محددة

- يعرّف [compose.restaurant-review.yaml](../../compose.restaurant-review.yaml) قاعدة متوقعة باسم `tallybox_restaurant_review` وحجمي `restaurant_review_pgdata` و`restaurant_review_media`. لم تظهر حاويات أو أحجام فعلية بهذه الأسماء؛ لا توجد قاعدة حية يمكن عد سجلاتها هناك.
- توجد حاويات متوقفة لمشاريع `store-system` و`store-system-standalone` و`tallybox-restaurant-test`، وبينها خدمة باسم `store-system-demo-1`. وحدات البيانات التابعة لها باقية، لكن محتوى قواعدها غير معلوم لأن الحاويات متوقفة. لم يُثبت أن أيًّا منها هو staging.

## 2. الوسائط والملفات التي قد تتأثر بإعادة ضبط

| البيئة/المسار | الجرد | التصنيف |
|---|---|---|
| وحدة وسائط المختبر `restaurant-clean_restaurant_test_media`، المسار داخل الحاوية `/app/media/company/tallybox-receipt-logo-384.png` | ملف واحد، 6,691 بايت. مسار الحجم: `/var/lib/docker/volumes/restaurant-clean_restaurant_test_media/_data/company/tallybox-receipt-logo-384.png` | شعار شركة/وسائط مستخدم — **PRESERVE** |
| وحدة وسائط 8500 `restaurant-test_restaurant_test_media` | 0 ملفات، 0 بايت | لا وسائط حالية؛ الوحدة نفسها **PRESERVE** |
| وسائط مساحة العمل الحالية [media/company/tallybox-receipt-logo-576.png](../../media/company/tallybox-receipt-logo-576.png) | ملف واحد، 7,218 بايت | وسائط شركة/مشروع — **PRESERVE** |
| نسخة الوسائط المحلية في `/home/sherif/store-system/media/company/tallybox-receipt-logo-576.png` | ملف واحد، 7,218 بايت | وسائط شركة/مشروع — **PRESERVE** |
| وحدات الوسائط للمكدسات المتوقفة | الوحدات ومساراتها مذكورة في قسم Docker أدناه؛ عدد الملفات والحجم **UNKNOWN** لأن نقاط تركيب Docker لم تكن متاحة للقراءة، ولم تُبدأ الحاويات | **PRESERVE** |
| Review media | الوحدة المتوقعة `restaurant_review_media` غير موجودة | لا يوجد مسار ملفات حالي معروف |

## 3. النسخ الاحتياطية وSQLite والشيفرة والإعدادات

### ملفات النسخ الاحتياطية الموجودة

الملفات التالية موجودة في كل من [backups/](/home/sherif/store-system-clean/backups) و[backups/](/home/sherif/store-system/backups). لم تُقرأ محتوياتها. جميعها **PRESERVE**:

| المسار في مساحة العمل الحالية | المسار في نسخة المشروع الأخرى | الحجم |
|---|---|---:|
| [restaurant-test-before-auditlog.dump](/home/sherif/store-system-clean/backups/restaurant-test-before-auditlog.dump) | [restaurant-test-before-auditlog.dump](/home/sherif/store-system/backups/restaurant-test-before-auditlog.dump) | 330,102 بايت |
| [restaurant-test-before-phase7.dump](/home/sherif/store-system-clean/backups/restaurant-test-before-phase7.dump) | [restaurant-test-before-phase7.dump](/home/sherif/store-system/backups/restaurant-test-before-phase7.dump) | 331,679 بايت |
| [restaurant-test-pre-pos-reset-20261026-1235.dump](/home/sherif/store-system-clean/backups/restaurant-test-pre-pos-reset-20261026-1235.dump) | [restaurant-test-pre-pos-reset-20261026-1235.dump](/home/sherif/store-system/backups/restaurant-test-pre-pos-reset-20261026-1235.dump) | 222,574 بايت |

### ملفات SQLite والمسارات الغائبة

- [db.sqlite3](/home/sherif/store-system-clean/db.sqlite3) و[db.sqlite3](/home/sherif/store-system/db.sqlite3) موجودان، وحجم كل منهما **0 بايت**. كلاهما **PRESERVE**، ولا يُعامل كقاعدة التشغيل الفعلية.
- المسارات `db_backup_01.sqlite3` إلى `db_backup_17.sqlite3` غير موجودة حاليًا في مساحة العمل. Git يعرضها كحذوفات سابقة؛ لم تُستعد ولم تُعامل كحذف جديد.
- المسار `templates/sales/create.html` غائب حاليًا ويظهر كحذف سابق في Git؛ لا يدخل في هذا الجرد كهدف reset.

### الشيفرة والإعدادات وملفات المشروع

تضم مساحة العمل الحالية 634 ملفًا خارج `.git`؛ منها 589 ملفًا في مجلدات الشيفرة والقوالب والأصول. **كلها PRESERVE**، بما في ذلك:

- [accounts/](../../accounts) (56 ملفًا)، [core/](../../core) (40)، [finance/](../../finance) (48)، [inventory/](../../inventory) (23)، [parties/](../../parties) (28)، [products/](../../products) (37)، [purchases/](../../purchases) (27).
- [restaurant/](../../restaurant) (116)، [reports/](../../reports) (15)، [sales/](../../sales) (61)، [tenancy/](../../tenancy) (17)، [store_system/](../../store_system) (8)، [templates/](../../templates) (92)، [static/](../../static) (21).

ملفات الإعداد الموجودة — **PRESERVE**. لم يُقرأ محتوى ملفات البيئة:

- [.env](../../.env) و[.restaurant-test.env](../../.restaurant-test.env).
- [Dockerfile](../../Dockerfile)، [Caddyfile](../../Caddyfile)، [compose.yaml](../../compose.yaml)، [compose.restaurant.yaml](../../compose.restaurant.yaml)، [compose.restaurant-review.yaml](../../compose.restaurant-review.yaml)، [compose.production.yaml](../../compose.production.yaml)، [requirements.txt](../../requirements.txt)، [manage.py](../../manage.py).
- [.github/copilot-instructions.md](../../.github/copilot-instructions.md)، [.clinerules/](../../.clinerules)، [.vscode/](../../.vscode)، [docs/audits/cp-uat-01-report.md](cp-uat-01-report.md).
- توجد كذلك نسخ إعدادات في [نسخة المشروع `/home/sherif/store-system`](../../../store-system) و[نسخة المشروع `/home/sherif/store-system-standalone`](../../../store-system-standalone). تُحفظ كاملة.

تحمل metadata لحاوية المختبر إشارة إلى `.compose-restaurant-clean-xlsx-temp.yaml`، لكن هذا المسار **غير موجود** في مساحة العمل حاليًا.

حالة Git الحالية غير نظيفة: توجد تغييرات وملفات غير متتبعة وحذوفات سابقة. من الحذوفات السابقة 17 مسارًا من `db_backup_01.sqlite3` إلى `db_backup_17.sqlite3`، إضافةً إلى `templates/sales/create.html`. لم تُنفذ أي عملية تنظيف Git أو استعادة أو تعديل.

## 4. الحاويات ووحدات Docker

حذف الحاوية لا يعني حذف وحدة البيانات المرتبطة بها؛ قواعد PostgreSQL والوسائط والنسخ الاحتياطية في وحدات مستقلة. المحتوى غير المتمكن من قراءته موسوم **UNKNOWN**، لا يُستنتج من اسم الوحدة.

### الحاويات

| المشروع/الحاوية | الحالة المرصودة | وحدات البيانات المرتبطة |
|---|---|---|
| `restaurant-clean-web-1` | تعمل؛ منفذ 8600 | `restaurant-clean_restaurant_test_media` |
| `restaurant-clean-db-1` | تعمل؛ PostgreSQL صحي | `restaurant-clean_restaurant_test_pgdata` |
| `restaurant-clean-kitchen-printer-worker-1` | تعمل | لا وحدات |
| `restaurant-test-web-1` | تعمل؛ منفذ 8500 | `restaurant-test_restaurant_test_media` |
| `restaurant-test-db-1` | تعمل؛ PostgreSQL صحي | `restaurant-test_restaurant_test_pgdata` |
| `restaurant-test-kitchen-printer-worker-1` | متوقفة (Exited 137) | لا وحدات |
| `store-system-web-1` | متوقفة (Exited 137) | `store-system_backups_data`, `store-system_media_data` |
| `store-system-db-1` | متوقفة (Exited 0) | `store-system_restaurant_test_pgdata` |
| `store-system-demo-1` | متوقفة (Exited 137) | `store-system_demo_backups_data`, `store-system_demo_media_data` |
| `store-system-generate-required-tenant-fields` | متوقفة (Exited 0) | `store-system_backups_data`, `store-system_media_data` |
| `store-system-generate-tenancy-migrations` | متوقفة (Exited 0) | `store-system_backups_data`, `store-system_media_data` |
| `store-system-standalone-web-1` | متوقفة (Exited 137) | `store-system-standalone_backups_data`, `store-system-standalone_media_data` |
| `store-system-standalone-db-1` | متوقفة (Exited 0) | `store-system-standalone_pgdata` |
| `tallybox-restaurant-test-web-1` | متوقفة (Exited 137) | `tallybox-restaurant-test_restaurant_test_media` |
| `tallybox-restaurant-test-db-1` | متوقفة (Exited 0) | `tallybox-restaurant-test_restaurant_test_pgdata` |

### وحدات Docker

كل مسار أدناه هو جذر الحجم الذي أظهره Docker تحت `/var/lib/docker/volumes/<volume>/_data`.

| الوحدة | الدور/الارتباط المرصود | حالة المحتوى |
|---|---|---|
| `restaurant-clean_restaurant_test_pgdata` | بيانات PostgreSQL للمختبر | قاعدة نشطة؛ جرد السجلات أعلاه |
| `restaurant-clean_restaurant_test_media` | وسائط المختبر | ملف واحد، 6,691 بايت؛ **PRESERVE** |
| `restaurant-test_restaurant_test_pgdata` | بيانات PostgreSQL لمشروع 8500 | قاعدة نشطة؛ جرد السجلات أعلاه |
| `restaurant-test_restaurant_test_media` | وسائط مشروع 8500 | فارغة حاليًا؛ **PRESERVE** |
| `store-system_restaurant_test_pgdata` | بيانات قاعدة لحاوية `store-system-db-1` المتوقفة | بيانات دائمة؛ السجلات غير قابلة للتحقق الآن |
| `store-system_restaurant_test_media` | وحدة وسائط منفصلة غير مرتبطة بحاوية حاليًا | المحتوى **UNKNOWN** |
| `store-system_pgdata` | اسم/وسم وحدة يشير إلى PostgreSQL؛ غير مرتبطة بحاوية حاليًا | المحتوى وقاعدة البيانات **UNKNOWN** |
| `store-system_media_data` | وسائط لمكدس `store-system` المتوقف | المحتوى **UNKNOWN** |
| `store-system_backups_data` | نسخ احتياطية لمكدس `store-system` المتوقف | المحتوى **UNKNOWN** |
| `store-system_demo_media_data` | وسائط خدمة Demo المتوقفة | المحتوى **UNKNOWN** |
| `store-system_demo_backups_data` | نسخ احتياطية لخدمة Demo المتوقفة | المحتوى **UNKNOWN** |
| `store-system-standalone_pgdata` | بيانات PostgreSQL لمكدس standalone المتوقف | المحتوى واسم قاعدة البيانات الفعلي **UNKNOWN** |
| `store-system-standalone_media_data` | وسائط مكدس standalone المتوقف | المحتوى **UNKNOWN** |
| `store-system-standalone_backups_data` | نسخ احتياطية لمكدس standalone المتوقف | المحتوى **UNKNOWN** |
| `tallybox-restaurant-test_restaurant_test_pgdata` | بيانات PostgreSQL لحاوية الاختبار المتوقفة | المحتوى **UNKNOWN** |
| `tallybox-restaurant-test_restaurant_test_media` | وسائط لحاوية الاختبار المتوقفة | المحتوى **UNKNOWN** |
| `659ec57e78b8b600798aba360763feb13a192bcfcc3c82e460231a87d4fb022c` | وحدة مجهولة، غير مرتبطة بحاوية حاليًا | **UNKNOWN / PRESERVE** |
| `55080e220a2169bb9724ad667f2b2211919663a43040b3ea49a4466b7a4ea4b4` | وحدة مجهولة، غير مرتبطة بحاوية حاليًا | **UNKNOWN / PRESERVE** |

أظهر Docker أن الوحدات `store-system_pgdata` و`store-system_restaurant_test_media` والحجميْن مجهولي الاسم أعلاه غير مرتبطة بحاوية حالية. لم تُفحص محتويات الوحدات المتوقفة أو غير المرتبطة؛ لم تُبدأ الحاويات ولم يُنشأ بديل للفحص.

## المرشحون والـmanifest المقترح

| البيئة | المرشح المحتمل فقط | الدليل | القرار الحالي |
|---|---|---|---|
| المختبر `restaurant-clean` | الطاولة 16 `UAT-CP01` والطلبات 65–67؛ الفاتورتان 31 و32 | علامة UAT واضحة، لكن الطلب 67 غير مدفوع وجلسة الصندوق 49 مفتوحة، وسجلات مالية وتدقيقية مرتبطة | **HOLD**؛ لا حذف قبل مراجعة المالك وإغلاق/معالجة العمل المفتوح |
| مرشح 8500 `restaurant-test` | مجموعة بيانات مطعم: الطلبات 7–26 والفواتير 8–23 والمرتجعات والإلغاءات المرتبطة | لا علامات Demo أو Retail قديم، والبيئة موصوفة بأنها test لا staging | **HOLD**؛ لا تُصنف كـstaging أو بيانات قابلة للإزالة دون تأكيد |
| `restaurant-review` | لا حاويات أو وحدات فعلية | تكوين فقط، بلا قاعدة أو ملفات حالية ظاهرة | لا هدف حالي |
| المشاريع/الأحجام المتوقفة | وحدات DB/media/backups المسماة في الجداول أعلاه | المحتويات غير معروفة، والهوية البيئية غير مؤكدة | **PRESERVE / UNKNOWN** |
| ملفات المصدر والإعدادات والنسخ الاحتياطية وSQLite والوسائط | جميع المسارات المدرجة أعلاه | ملفات مشروع أو بيانات دائمة/مستخدم | **PRESERVE** |

**قائمة الحذف المقترحة حاليًا فارغة (0 عناصر).** لا توجد مجموعة Demo/Retail مؤكدة بالكامل، وهوية staging غير محسومة، كما يوجد في المختبر صندوق مفتوح وطلب غير مدفوع. هذا المستند جرد للمراجعة فقط، وليس تفويضًا بالحذف أو إعادة الضبط.
