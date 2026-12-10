from django.conf import settings
from django.db import models


class Question(models.Model):
    """Something staff asked that the assistant could not answer (or answered badly).

    The owner reads these and may write the answer themselves; a written answer is used by
    the assistant from then on, for the same question and for ones worded like it."""
    AUDIENCE_ALL = 'all'
    AUDIENCE_MANAGERS = 'managers'
    AUDIENCE_CHOICES = [(AUDIENCE_ALL, 'كل الموظفين'), (AUDIENCE_MANAGERS, 'المالك والمدير فقط')]
    REASON_UNKNOWN = 'unknown'
    REASON_UNHELPFUL = 'unhelpful'
    REASON_CHOICES = [(REASON_UNKNOWN, 'لم يجد إجابة'), (REASON_UNHELPFUL, 'الإجابة لم تُفد')]

    text = models.CharField('السؤال', max_length=300)
    key = models.CharField(max_length=300, unique=True)   # normalised text: one row per question
    reason = models.CharField('السبب', max_length=12, choices=REASON_CHOICES, default=REASON_UNKNOWN)
    times = models.PositiveIntegerField('عدد المرات', default=1)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                             on_delete=models.SET_NULL, related_name='+', verbose_name='آخر من سأل')
    page = models.CharField('الشاشة', max_length=120, blank=True)
    answer = models.TextField('الإجابة', blank=True)
    audience = models.CharField('من يرى الإجابة', max_length=10, choices=AUDIENCE_CHOICES, default=AUDIENCE_ALL)
    done = models.BooleanField('تمت المراجعة', default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['done', '-last_at']
        verbose_name = 'سؤال للمساعد'
        verbose_name_plural = 'أسئلة المساعد'

    def __str__(self):
        return self.text
