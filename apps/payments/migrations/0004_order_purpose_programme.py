# Programme registrations are paid through orders (purpose PROGRAMME).
# Only the purpose's choices and check constraint change.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('payments', '0003_guest_checkout'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='order',
            name='order_purpose_valid',
        ),
        migrations.AlterField(
            model_name='order',
            name='purpose',
            field=models.CharField(choices=[('MEMBERSHIP', 'Membership'), ('DONATION', 'Donation to the foundation'), ('OFFERING', 'Personal offering to Dr. Jan'), ('EVENT', 'Event'), ('PROGRAMME', 'Programme registration')], max_length=10),
        ),
        migrations.AddConstraint(
            model_name='order',
            constraint=models.CheckConstraint(condition=models.Q(('purpose__in', ['MEMBERSHIP', 'DONATION', 'OFFERING', 'EVENT', 'PROGRAMME'])), name='order_purpose_valid'),
        ),
    ]
