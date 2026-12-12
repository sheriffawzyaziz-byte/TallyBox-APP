# مقترح مصفوفة الأدوار والصلاحيات

## الغرض والنطاق

هذا مقترح لتوزيع الصلاحيات الحالية على الأدوار التي اقترحها مالك النظام، وليس تغييراً على التطبيق أو منحاً فعلياً للصلاحيات. يستند إلى سجل الصلاحيات الحالي في `accounts/authorities.py` وإلى نقاط التحقق في الشاشات والخدمات.

النظام مخصص لإدارة المطاعم؛ لذلك لا يتضمن المقترح شاشة البيع التقليدي أو صلاحية `sales.access`. كما لا يقترح صلاحيات HR أو تصدير سجل التدقيق أو المصادقة الثنائية، لعدم وجود وظائف حالية لها.

## الخلاصة التنفيذية

1. اعتماد الأدوار التشغيلية: **Owner، Accountant، Cost Controller، Purchasing، Storekeeper، Restaurant Manager، Cashier**.
2. عدم جعل **Admin / System Administrator** دوراً عادياً ضمن مصفوفة الشركة. حساب Django ذي `is_superuser` يتجاوز فحوص الصلاحيات، ولذلك يجب أن يبقى حساباً تقنياً محدود العدد، منفصلاً عن أدوار الموظفين.
3. منح أقل مجموعة صلاحيات تتيح أداء مهام الدور، مع إبقاء صلاحيات الاعتماد منفصلة عن الإنشاء والعد.
4. عدم منح صلاحيات تجاوز موافقة المدير (`restaurant.can_*`) كإعداد افتراضي لمدير المطعم؛ الأفضل أن يستخدم صلاحيات الموافقة ذات التدقيق مثل `pos.approve_discount`.
5. الصلاحيات المقترحة أدناه لا تعني أن كل شاشة تستخدم الإذن بالاتساع نفسه؛ بعض الأذونات تجمع إجراءات متعددة أو قديمة، وتحتاج مراجعة قبل اعتمادها نهائياً.

## المصفوفة المقترحة

الرموز:

- **أساسي**: يمنح عادةً لهذا الدور.
- **اختياري**: يمنح فقط إذا كانت المسؤولية الفعلية تتطلبه.
- **لا يمنح**: لا يدخل في الدور الافتراضي.

| الدور المقترح | الصلاحيات الأساسية | اختيارية حسب سياسة المطعم | لا تمنح افتراضياً |
|---|---|---|---|
| **Owner — مالك الشركة** | `dashboard.view`، `manage.view_settings`، `manage.edit_settings`، `manage.create_roles`، `manage.create_users`، صلاحيات التقارير المالية والتشغيلية: `reports.view_sales`، `reports.view_payments`، `reports.view_tills`، `reports.view_voids_returns`، `reports.view_inventory`، `reports.view_cost_adjustments`، مع `inventory.view_costs` | `manage.manage_till` إذا كان المالك يدير الخزينة بنفسه؛ صلاحيات التشغيل عند الحاجة الفعلية | `restaurant.can_void_sent_items`، `restaurant.can_comp_items`، `restaurant.can_apply_discount`، `restaurant.can_process_returns`، وصلاحيات العد والاعتماد معاً أو إنشاء وترحيل المشتريات معاً |
| **Admin — مسؤول النظام** | لا ينشأ كدور موظف افتراضي. يستخدم حساب `is_superuser` تقني مخصص عند الحاجة لإدارة النظام | إذا كان المقصود مدير شركة لا مسؤول Django: استخدم دور Owner أو دوراً إدارياً مخصصاً بصلاحيات `manage.*` المطلوبة فقط | لا تمنح `is_superuser` لحسابات التشغيل اليومية أو لمجرد أن المسمى الوظيفي “Admin” |
| **Accountant — المحاسب** | `reports.view_sales`، `reports.view_payments`، `reports.view_tills`، `reports.view_voids_returns`، `reports.view_inventory`، `reports.view_cost_adjustments`، `inventory.view`، `inventory.view_costs`، `pos.view_till_variance`، `pos.print_till_report`، `inventory.approve_stocktake` | `manage.view_settings` للقراءة عند الحاجة؛ `reports.view_inventory` و`inventory.view_costs` وفق الحاجة المحاسبية | `inventory.count_stocktakes`، `inventory.create_purchases`، `inventory.post_purchases`، `manage.manage_till` |
| **Cost Controller — مراقب التكلفة** | `inventory.view`، `inventory.view_costs`، `reports.view_inventory`، `reports.view_cost_adjustments` | `reports.view_sales` لتحليل تكلفة الطعام مقارنة بالمبيعات؛ `inventory.count_stocktakes` للمشاركة في العد؛ `restaurant.manage_menu` إذا كان مسؤولاً فعلياً عن مراجعة الوصفات والتكلفة | `inventory.approve_stocktake`، `inventory.create_purchases`، `inventory.post_purchases` |
| **Purchasing — مسؤول المشتريات** | `inventory.view`، `inventory.manage_suppliers`، `inventory.create_purchases` | `reports.view_inventory` لمراجعة مستويات المخزون؛ `inventory.manage_products` فقط إذا كان مسؤولاً عن إنشاء/تعديل تعريفات المواد | `inventory.post_purchases`، `inventory.approve_stocktake`، صلاحيات تكلفة المخزون الحساسة إلا عند الحاجة |
| **Storekeeper — أمين المخزن** | `inventory.view`، `inventory.count_stocktakes` | `inventory.create_transfers`، `inventory.dispatch_transfers`، `inventory.receive_transfers` وفق توزيع المهام بين الفروع؛ `inventory.post_purchases` فقط إذا كان مسؤول الاستلام والترحيل فعلياً | `inventory.create_purchases`، `inventory.approve_stocktake`، `inventory.view_costs` ما لم تتطلب وظيفته الاطلاع على التكلفة |
| **Restaurant Manager — مدير المطعم** | `restaurant.access`، `restaurant.manage_orders`، `restaurant.manage_tables`، `pos.open_day`، `pos.open_till`، `pos.close_till`، `pos.print_till_report`، `pos.transfer_orders`، `pos.view_till_variance`، `pos.approve_discount`، `pos.approve_late_return`، `reports.view_sales`، `reports.view_voids_returns`، `reports.view_tills` | `restaurant.manage_menu`، `restaurant.manage_modified_discounts`، `pos.end_of_day`، `reports.view_payments`، `manage.manage_till` حسب مسؤوليات الإقفال والخزينة | صلاحيات تجاوز الموافقة `restaurant.can_*` افتراضياً؛ صلاحيات إدارة المستخدمين والأدوار والإعدادات العامة |
| **Cashier — الكاشير** | `pos.access`، `restaurant.access`، `restaurant.manage_orders`، `pos.open_till`، `pos.close_till`، `pos.print_till_report`، `pos.print_receipts`، `pos.reprint_guest_check`، `pos.reprint_invoice`، `pos.reprint_payment_receipt` | `pos.transfer_orders` إذا كان نقل الطلبات جزءاً من سير العمل؛ `pos.apply_discount` فقط بعد التأكد من أن نقطة الاستخدام محمية فعلياً | `pos.view_till_variance`، `pos.end_of_day`، `pos.approve_discount`، `pos.approve_late_return`، `reports.*`، صلاحيات المخزون والخزينة |

## الاختيارات العملية في شاشة Create Role

الأسماء بين علامتي اقتباس أدناه مطابقة لتسميات مربعات الاختيار الظاهرة في الشاشة المفتوحة. استخدم الاسم الإنجليزي للدور؛ الكلمات المكتوبة **اختياري** لا تُحدد إلا إذا كانت المسؤولية موجودة فعلاً.

### Owner

حدد:

- **Dashboard Authorities**: `View dashboard`
- **Manage Authorities**: `View system settings`، `Edit system settings`، `Create roles`، `Add user`
- **Reports Authorities**: `View Payments report`، `View Sales report`، `View Inventory report`، `View Cost Adjustment History`، `View Tills Report`، `View Voids & Returns Report`
- **Inventory Authorities**: `View inventory`، `View inventory costs`

اختياري: `Manage tills and treasury` إذا كان المالك يدير الخزينة بنفسه. لا تستخدم **Toggle All** لهذا الدور، ولا تمنحه تلقائياً كل صلاحيات التشغيل والاعتماد.

### Admin / System Administrator

لا تنشئه من شاشة **Create Role** إذا كان المقصود مسؤول Django التقني. الدور العادي لا يعادل `is_superuser`، وحساب superuser يتجاوز فحوص الصلاحيات. إذا كان المقصود مدير شركة/موظف إداري، أنشئ له دوراً تجارياً محدوداً (عادةً Owner) بدلاً من تسميته System Administrator.

### Accountant

حدد:

- **Inventory Authorities**: `View inventory`، `View inventory costs`، `Approve stocktakes`
- **Reports Authorities**: `View Payments report`، `View Sales report`، `View Inventory report`، `View Cost Adjustment History`، `View Tills Report`، `View Voids & Returns Report`
- **POS Authorities**: `View till variances`، `Print till report`

اختياري: **Manage Authorities** → `View system settings` للقراءة فقط. لا تحدد `Count stocktakes` أو صلاحيات الشراء.

### Cost Controller

حدد:

- **Inventory Authorities**: `View inventory`، `View inventory costs`
- **Reports Authorities**: `View Inventory report`، `View Cost Adjustment History`

اختياري: `View Sales report` لتحليل تكلفة الطعام مقارنة بالمبيعات؛ و`Count stocktakes` إذا كان الموظف يشارك في العد. لا تحدد `Approve stocktakes`. لا تمنح `Manage menu` إلا إذا كان مسؤولاً عن تعديل الوصفات/القوائم، لأن الإذن يسمح بإدارة القائمة وليس قراءة التكلفة فقط.

### Purchasing

حدد:

- **Inventory Authorities**: `View inventory`، `Manage suppliers`، `Create purchases`

اختياري: `View Inventory report` لمراجعة مستويات المخزون؛ `Manage products` فقط إذا كان مسؤولاً عن إنشاء/تعديل تعريفات المواد. لا تحدد `Post purchases` لهذا الدور إذا كان مطلوباً فصل الإنشاء عن الترحيل.

### Storekeeper

حدد:

- **Inventory Authorities**: `View inventory`، `Count stocktakes`

اختياري بحسب سير العمل:

- `Create inventory transfers` لإنشاء التحويل.
- `Dispatch inventory transfers` للإرسال من الفرع المصدر.
- `Receive inventory transfers` للاستلام في الفرع الوجهة.
- `Post purchases` إذا كان أمين المخزن هو الموظف المسؤول عن ترحيل إيصال الاستلام.

إذا منحت `Post purchases` لأمين المخزن، لا تمنح المستخدم نفسه `Create purchases` عبر دور آخر. ولا تمنحه `Approve stocktakes` إذا شارك في العد.

### Restaurant Manager

حدد:

- **Restaurant Authorities**: `Access restaurant`، `Manage orders`
- **POS Authorities**: `Add and Edit Table`، `Open business day`، `Open till`، `Close own till`، `Print till report`، `View till variances`، `Approve discounts`، `Approve late returns`
- **Reports Authorities**: `View Sales report`، `View Tills Report`، `View Voids & Returns Report`

اختياري: `Transfer open orders`، `End of Day`، `View Payments report`، `Manage menu`، `Open and manage Modified Discounts`. أضف `Manage tills and treasury` فقط إذا كان مدير المطعم يدير الخزينة. اترك صلاحيات `Void sent items without PIN` و`Comp items without PIN` و`Apply discounts without PIN` و`Process returns without PIN` غير محددة؛ فهي تتجاوز آلية الموافقة.

### Cashier

حدد:

- **POS Authorities**: `Access POS`، `Open till`، `Close own till`، `Print till report`، `Print receipts`، `Reprint Guest Check`، `Reprint Invoice`، `Reprint Payment Receipt`
- **Restaurant Authorities**: `Access restaurant`، `Manage orders`

اختياري: `Transfer open orders` إذا كان الكاشير ينقل الطلبات بين ورديات/كاشيرين. لا تحدد `View till variances` أو `End of Day` أو صلاحيات التقارير أو موافقات المدير أو أي صلاحية مخزون. لا تحدد `Complete sales` أو `Cancel unpaid sales`؛ فهما مرتبطتان بمسارات فواتير البيع القديمة وليستا بديلاً عن صلاحيات طلبات المطعم.

### قاعدة قبل الضغط على Create Role

- لا تجمع في دور واحد `Create purchases` و`Post purchases`.
- لا تجمع `Count stocktakes` و`Approve stocktakes`.
- لا تعتبر ظهور الإذن في الشاشة دليلاً كافياً على أن كل مسار خادمي يطبقه؛ تجنب منح الأذونات التي وصفها هذا المقترح بأنها تحتاج تحققاً حتى تُراجع نقاط استخدامها.
- أنشئ الأدوار واحداً تلو الآخر بأسماء واضحة، ولا تستخدم زر `Toggle All`.

## ملاحظات وتفسير حسب الدور

### Owner مقابل Admin

- **Owner** دور أعمال داخل الشركة، وتُمنح صلاحياته عبر `RolePermission` وتظل خاضعة لسياق الفرع.
- **Admin / System Administrator** ليس مرادفاً آمناً لدور الشركة: `is_superuser` يتجاوز فحوص الصلاحيات، ويجب حصره في حساب تقني موثوق واستخدامه عند الحاجة الإدارية فقط.
- الصلاحيات الحالية لا تتضمن `company.manage` أو `system.admin`؛ لا ينبغي اختراعها في المصفوفة على أنها موجودة.
- الدور Owner المقترح لا يساوي تلقائياً superuser. يمكن منح الصلاحيات المدرجة له، مع إبقاء عمليات اعتماد المخزون الحساسة منفصلة.

### Accountant وCost Controller

- المحاسب يراجع التقارير ويعتمد فروقات الجرد؛ لا ينفذ العد نفسه في المصفوفة الافتراضية.
- مراقب التكلفة يراجع تكلفة المخزون وتعديلات التكلفة، ويمكنه عد الجرد إذا كانت هذه ضمن وظيفته؛ لا يعتمد الفروقات التي شارك في عدها.
- يتجنب الدوران صلاحيات إنشاء وترحيل المشتريات معاً. تقييد الفصل مرتبط بهوية المستخدم، حتى لو حصل المستخدم على أدوار متعددة.

### Purchasing وStorekeeper

- Purchasing ينشئ طلبات الشراء، أما ترحيل فاتورة الشراء/إيصال الاستلام فيبقى منفصلاً.
- Storekeeper يستلم أو يرسل التحويلات ويشارك في العد بحسب توزيع المهام. الاستلام والترحيل المالي ليسا تلقائياً جزءاً من دور أمين المخزن؛ يعتمد ذلك على سياسة العمل.
- فصل `inventory.create_transfers` و`inventory.dispatch_transfers` و`inventory.receive_transfers` يسمح بإسناد الإنشاء والإرسال والاستلام إلى أشخاص مختلفين.

### Restaurant Manager وCashier

- مدير المطعم يدير سير الطلبات والجداول ويعالج طلبات الموافقة، لكنه لا يحصل تلقائياً على صلاحيات تخطي الموافقة.
- الكاشير يعالج الطلبات اليومية ويغلق ورديته فقط؛ لا يطّلع على تقارير الأرباح أو فروقات جميع الورديات ولا يغلق يوم العمل ما لم تنص سياسة التشغيل على ذلك.
- `restaurant.manage_orders` مستخدمة لإجراءات تشغيلية في دورة الطلبات، لذا هي مطلوبة إلى جانب `restaurant.access` لدور الكاشير في التهيئة المقترحة.

## قيود فصل المهام

ينبغي الحفاظ على القيود التالية على مستوى المستخدم، لا الاكتفاء بتوزيعها على أسماء الأدوار:

| العملية | الفصل المطلوب |
|---|---|
| المشتريات | لا يجمع المستخدم `inventory.create_purchases` و`inventory.post_purchases` |
| الجرد | لا يجمع المستخدم `inventory.count_stocktakes` و`inventory.approve_stocktake` |
| التحويلات | تبقى صلاحيات الإنشاء والإرسال والاستلام مستقلة ويمكن إسنادها لأشخاص مختلفين |
| حساب النظام | لا يستخدم حساب `is_superuser` كحساب كاشير أو مدير مطعم اعتيادي |

تنبيه: فحوص التعارض في واجهات إدارة الأدوار والمستخدمين لا تغني عن التحقق في أي مسار إداري بديل أو استيراد أو تكامل مستقبلي. ينبغي أن تظل قواعد فصل المهام مغطاة باختبارات خادمية، لا بعناصر الواجهة فقط.

## صلاحيات حالية تحتاج حذراً قبل تعيينها

- `inventory.spot_check` ما زالت مستخدمة في وظائف منها أرصدة الافتتاح والهدر ومسار الجرد القديم؛ لا تعاملها كمرادف بسيط لـ`inventory.count_stocktakes`.
- `inventory.manage_products` تسمح بإنشاء/تعديل المواد؛ لا تساوي مجرد رؤية المخزون.
- `inventory.view_costs` تعرض معلومات تكلفة؛ افصلها عن `inventory.view`.
- `manage.manage_till` أوسع من قراءة تقرير الوردية؛ تشمل وظائف إدارة الخزينة.
- `restaurant.can_void_sent_items` و`restaurant.can_comp_items` و`restaurant.can_apply_discount` و`restaurant.can_process_returns` هي صلاحيات تجاوز موافقة، وليست صلاحيات اعتماد إدارية عادية.
- `pos.edit_cart` و`pos.apply_discount` مسجلتان، لكن يجب التأكد من وجود تحقق خادمي فعلي في كل مسار يعتمد عليهما قبل إدخالهما في دور افتراضي.
- لا تستخدم `pos.cancel_sales` كصلاحية لإلغاء طلب مطعم دون التحقق من ربطها الفعلي بسير الطلبات؛ اسمها وتاريخها مرتبطان بفواتير البيع القديمة.

## طريقة التطبيق المقترحة

1. اعتماد أسماء الأدوار ومسؤوليات كل منها، خصوصاً تعريف **Admin**: مسؤول نظام تقني أم مدير شركة.
2. مراجعة الصلاحيات الاختيارية مع صاحب العمل، وتثبيت من يقوم بترحيل استلام المشتريات وإقفال اليوم والخزينة.
3. إنشاء الأدوار على مستوى الشركة وتعيينها للفروع المطلوبة فقط؛ لا توحّد حساباً واحداً على كل الفروع دون حاجة.
4. اختبار كل دور على الشاشات والعمليات المسموح بها والمرفوضة، بما فيها طلبات POST المباشرة.
5. مراجعة حسابات `is_superuser` وفصلها عن حسابات التشغيل، ثم تدقيق تعيينات الأدوار بعد النشر.

هذا الملف توصية فنية أولية؛ لا يغيّر أدوار قاعدة البيانات ولا يمنح أو يسحب أي صلاحية.
