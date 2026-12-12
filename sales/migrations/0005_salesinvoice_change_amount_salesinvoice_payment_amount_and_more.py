from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0004_salesinvoice_discount_amount_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='salesinvoice',
            name='change_amount',
            field=models.DecimalField(decimal_places=2, default=0, max_digits=18),
        ),
        migrations.AddField(
            model_name='salesinvoice',
            name='payment_amount',
            field=models.DecimalField(decimal_places=2, default=0, max_digits=18),
        ),
        migrations.AddField(
            model_name='salesinvoice',
            name='payment_status',
            field=models.CharField(choices=[('pending', 'قيد الانتظار'), ('paid', 'مدفوع'), ('partial', 'جزئي')], default='paid', max_length=20),
        ),
        migrations.AddField(
            model_name='salesinvoice',
            name='payment_type',
            field=models.CharField(choices=[('cash', 'نقداً'), ('card', 'بطاقة'), ('transfer', 'تحويل'), ('installment', 'تقسيط')], default='cash', max_length=20),
        ),
        migrations.AddField(
            model_name='salesinvoice',
            name='received_amount',
            field=models.DecimalField(decimal_places=2, default=0, max_digits=18),
        ),
    ]
