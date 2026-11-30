from django.urls import path

from . import views

app_name = 'submissions'

urlpatterns = [
    path('submit/', views.submit, name='submit'),
    path('submit/access/', views.access, name='access'),
    path('submit/mine/', views.mine, name='mine'),
    path('submit/mine/<int:number>/', views.edit, name='edit'),
    path('submit/logout/', views.logout, name='logout'),
]
