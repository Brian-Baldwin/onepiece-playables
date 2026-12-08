from django.urls import path

from . import views

app_name = "cards"

urlpatterns = [
    path("", views.playables, name="playables"),
    path("card/<str:number>/", views.card_detail, name="card_detail"),
]
