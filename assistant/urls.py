from django.urls import path

from . import views

app_name = 'assistant'
urlpatterns = [
    path('ask/', views.ask, name='ask'),
    path('suggest/', views.suggest, name='suggest'),
    path('entry/', views.entry, name='entry'),
    path('feedback/', views.feedback, name='feedback'),
    path('questions/', views.questions, name='questions'),
    path('questions/<int:pk>/', views.question_save, name='question_save'),
]
