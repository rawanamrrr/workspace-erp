import json
import re
import threading

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import F
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from . import access, catalog
from .models import Question
from .text import normalize, without_name

DENIED = 'هذا الإجراء خارج صلاحياتك، راجع المدير.'
MAX_OPEN_QUESTIONS = 2000

# question, reply, and the face ديڤو makes with it (static/assistant/divo/<mood>.webp)
SMALL_TALK = [
    (r'(السلام عليكم|سلام عليكم|سلامو عليكو)', 'وعليكم السلام ورحمة الله. أنا ديڤو، اكتب سؤالك أو اختر من الأسئلة التالية.', 'greeting'),
    (r'(شكرا|متشكر|متشكره|تسلم|تسلمي|thanks|thank you|ميرسي|جزاك الله خيرا?)', 'العفو، سعيد أنني أفدتك. أنا هنا إذا احتجت أي شيء آخر.', 'wink'),
    (r'(اهلا|هاي|هلو|مرحبا|صباح الخير|مساء الخير|hi|hello|ازيك|عامل ايه)', 'أهلاً بك! أنا ديڤو. اكتب سؤالك أو اختر من الأسئلة التالية.', 'greeting'),
    (r'الساعه كام', 'الساعة ظاهرة في شريط الجهاز أسفل الشاشة. أما أسئلة النظام فأنا هنا لها.', 'wink'),
    (r'(تمام|ماشي|اوك|ok|okay|حاضر|خلاص|كويس)', 'تمام. اكتب سؤالك متى احتجت.', 'happy'),
]


def _body(request):
    try:
        data = json.loads(request.body or '{}')
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def _log(user, text, page, reason):
    key = normalize(text)[:300]
    if len(key) < 3:
        return
    if Question.objects.filter(key=key).update(times=F('times') + 1, user=user, page=page, reason=reason):
        q = Question.objects.get(key=key)
        if q.done and not q.answer:
            q.done = False
        q.save()                        # moves it up the owner's list
    elif Question.objects.count() < MAX_OPEN_QUESTIONS:
        Question.objects.create(key=key, text=text, user=user, page=page, reason=reason)


@login_required
@require_POST
def ask(request):
    data = _body(request)
    text = ' '.join(str(data.get('text', '')).split())[:300]
    page = str(data.get('page', ''))[:120]
    if not normalize(text):
        return JsonResponse({'type': 'say', 'text': 'اكتب سؤالك أولاً.', 'mood': 'happy'})
    text = without_name(text) or 'أهلا'                 # only his name: a greeting
    plain = normalize(text)
    for pattern, reply, mood in SMALL_TALK:
        if re.fullmatch(pattern + r'( \w+)?', plain):
            return JsonResponse({'type': 'say', 'text': reply, 'mood': mood,
                                 'items': catalog.suggestions(request.user, page, 4)})

    kind, found = catalog.ask(request.user, text, page)
    if kind == 'answer':
        return JsonResponse({'type': 'answer', 'entry': catalog.full(request.user, found)})
    if kind == 'denied':
        return JsonResponse({'type': 'say', 'text': DENIED, 'mood': 'surprised'})
    if kind == 'choose':
        return JsonResponse({'type': 'choose', 'text': 'هل تقصد أحد هذه؟', 'none': True, 'mood': 'unsure',
                             'items': [catalog.brief(e) for e in found]})
    _log(request.user, text, page, Question.REASON_UNKNOWN)
    return JsonResponse({
        'type': 'choose' if found else 'say', 'mood': 'sad',
        'text': 'عذراً، لم أجد إجابة لهذا السؤال. سجّلته ليراه المدير ويضيف إجابته. جرّب كلمات أخرى'
                + (' أو اختر الأقرب:' if found else '.'),
        'items': [catalog.brief(e) for e in found]})


@login_required
@require_GET
def suggest(request):
    if not catalog.index.cache_info().currsize:      # ready by the time the question is typed
        threading.Thread(target=catalog.index, daemon=True).start()
    return JsonResponse({'items': catalog.suggestions(request.user, request.GET.get('page', ''))})


@login_required
@require_POST
def entry(request):
    """One explanation, and (tour=true) its steps for the screen. Permission is tested again
    here: the key comes from the browser."""
    data = _body(request)
    found = catalog.entries().get(str(data.get('key', '')))
    if found is None or not catalog.can_see(request.user, found):
        return JsonResponse({'type': 'say', 'text': DENIED, 'mood': 'surprised'}, status=403)
    if data.get('tour'):
        return JsonResponse({'type': 'tour', 'tour': catalog.tour(request.user, found)})
    return JsonResponse({'type': 'answer', 'entry': catalog.full(request.user, found)})


@login_required
@require_POST
def feedback(request):
    """«لم تُفد»: the owner sees the question with the ones that had no answer."""
    data = _body(request)
    text = ' '.join(str(data.get('text', '')).split())[:300]
    if text:
        _log(request.user, text, str(data.get('page', ''))[:120], Question.REASON_UNHELPFUL)
    return JsonResponse({'ok': True})


def _owner_only(user):
    if not access.is_owner(user):
        raise PermissionDenied


@login_required
def questions(request):
    _owner_only(request.user)
    rows = Question.objects.select_related('user')
    show = request.GET.get('show', 'open')
    if show == 'answered':
        rows = rows.exclude(answer='')
    elif show != 'all':
        show, rows = 'open', rows.filter(done=False)
    rows = list(rows[:300])
    for q in rows:
        q.page_title = catalog.page_title(q.page)
    return render(request, 'assistant/questions.html', {
        'title': 'أسئلة المساعد', 'rows': rows, 'show': show,
        'open_count': Question.objects.filter(done=False).count()})


@login_required
@require_POST
def question_save(request, pk):
    _owner_only(request.user)
    q = get_object_or_404(Question, pk=pk)
    action = request.POST.get('action')
    if action == 'delete':
        q.delete()
        messages.success(request, 'حُذف السؤال.')
    elif action == 'done':
        Question.objects.filter(pk=pk).update(done=True)
    else:
        q.answer = request.POST.get('answer', '').strip()[:4000]
        if request.POST.get('audience') in dict(Question.AUDIENCE_CHOICES):
            q.audience = request.POST['audience']
        q.done = bool(q.answer)
        q.save()
        messages.success(request, 'حُفظت الإجابة، وسيستخدمها المساعد من الآن.' if q.answer else 'أُزيلت الإجابة.')
    return redirect('assistant:questions')
