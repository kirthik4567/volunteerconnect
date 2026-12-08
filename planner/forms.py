from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User

from .models import Announcement, Event, Profile, Role, Shift

DT_FORMAT = "%Y-%m-%dT%H:%M"


class RegisterForm(UserCreationForm):
    """Username + password only: no personal data is collected."""

    class Meta:
        model = User
        fields = ("username",)

    def save(self, commit=True):
        user = super().save(commit=commit)
        if commit:
            Profile.objects.create(user=user, role=Role.VOLUNTEER, is_approved=False)
        return user


class EventForm(forms.ModelForm):
    class Meta:
        model = Event
        fields = ("title", "description", "venue")


class ShiftForm(forms.ModelForm):
    class Meta:
        model = Shift
        fields = ("event", "zone", "title", "starts_at", "ends_at", "capacity")
        widgets = {
            "starts_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format=DT_FORMAT),
            "ends_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format=DT_FORMAT),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["starts_at"].input_formats = [DT_FORMAT]
        self.fields["ends_at"].input_formats = [DT_FORMAT]


class AnnouncementForm(forms.ModelForm):
    class Meta:
        model = Announcement
        fields = ("event", "message")
