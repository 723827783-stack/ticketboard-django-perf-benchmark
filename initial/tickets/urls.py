from django.urls import path

from tickets import board, views

urlpatterns = [
    path("tickets/", views.ticket_list, name="ticket-list"),
    path("tickets/<int:pk>/", views.ticket_detail, name="ticket-detail"),
    path("stats/", views.ticket_stats, name="ticket-stats"),
    path("board/", board.board, name="board"),
]
