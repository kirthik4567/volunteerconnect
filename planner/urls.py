from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("", views.board, name="board"),
    path("register/", views.register, name="register"),
    path("login/", auth_views.LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("my-shifts/", views.my_shifts, name="my_shifts"),
    path("api/shifts/", views.api_shifts, name="api_shifts"),
    path("shifts/<int:shift_id>/signup/", views.signup, name="signup"),
    path("signups/<int:signup_id>/withdraw/", views.withdraw, name="withdraw"),
    path("coordinator/", views.coordinator, name="coordinator"),
    path("coordinator/events/new/", views.event_create, name="event_create"),
    path("coordinator/shifts/new/", views.shift_create, name="shift_create"),
    path("coordinator/volunteers/<int:profile_id>/approve/", views.approve, name="approve"),
    path("coordinator/shifts/<int:shift_id>/capacity/", views.update_capacity, name="update_capacity"),
    path("coordinator/signups/<int:signup_id>/attendance/", views.attendance, name="attendance"),
    path("coordinator/announce/", views.announce, name="announce"),
    path("audit/", views.audit, name="audit"),
]
