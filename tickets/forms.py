from django import forms
from django.contrib.auth import get_user_model

from .priority import IMPACT_CHOICES, URGENCY_CHOICES
from .roles import AGENTS, MANAGERS
from .triage import CATEGORY_LABELS


class NewTicketForm(forms.Form):
    subject = forms.CharField(
        max_length=150,
        widget=forms.TextInput(attrs={"placeholder": "e.g. Printer in the front office won't print"}),
    )
    description = forms.CharField(max_length=5000, widget=forms.Textarea(attrs={
        "rows": 6, "placeholder": "What happened, what you've tried, and any error message"}))
    impact = forms.TypedChoiceField(choices=IMPACT_CHOICES, coerce=int, widget=forms.RadioSelect,
                                    label="Who is affected?", initial=3)
    urgency = forms.TypedChoiceField(choices=URGENCY_CHOICES, coerce=int, widget=forms.RadioSelect,
                                     label="How much does it stop your work?", initial=3)

    def clean_subject(self):
        subject = self.cleaned_data["subject"].strip()
        if len(subject) < 5:
            raise forms.ValidationError("Please describe the problem in a few words.")
        return subject


class CommentForm(forms.Form):
    body = forms.CharField(max_length=5000, label="Reply", widget=forms.Textarea(attrs={"rows": 3}))
    internal = forms.BooleanField(required=False, label="Internal note (hidden from requester)")
    wait_for_requester = forms.BooleanField(required=False, label="Ask requester and pause the SLA clock")


class ResolveForm(forms.Form):
    note = forms.CharField(min_length=10, max_length=5000, label="What fixed it?",
                           widget=forms.Textarea(attrs={"rows": 3}))


class ReopenForm(forms.Form):
    reason = forms.CharField(max_length=2000, label="What's still wrong?", widget=forms.Textarea(attrs={"rows": 2}))


class AssignForm(forms.Form):
    assignee = forms.ModelChoiceField(queryset=None, required=False, label="Assign to", empty_label="Unassigned")
    category = forms.ChoiceField(choices=list(CATEGORY_LABELS.items()), label="Category")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assignee"].queryset = (
            get_user_model().objects.filter(is_active=True, groups__name__in=[AGENTS, MANAGERS])
            .distinct().order_by("username")
        )
