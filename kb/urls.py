from django.urls import path

from . import views

app_name = "kb"

urlpatterns = [
    path("", views.index, name="index"),
    path("<int:pk>/", views.article, name="article"),
    path("<int:pk>/vote/", views.vote, name="vote"),
]
