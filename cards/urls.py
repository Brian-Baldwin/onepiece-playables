from django.urls import path

from . import views

app_name = "cards"

urlpatterns = [
    path("", views.playables, {"game_key": "onepiece"}, name="playables"),
    path("pokemon/", views.playables, {"game_key": "pokemon"}, name="pokemon"),
    path("card/<str:slug>/", views.card_detail, name="card_detail"),
]
