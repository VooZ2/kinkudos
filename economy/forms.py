from zoneinfo import ZoneInfo, available_timezones

from django import forms
from django.contrib.auth import get_user_model, password_validation
from django.contrib.auth.forms import PasswordResetForm, SetPasswordForm, UserCreationForm
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.html import format_html
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _
from pillow_heif import register_heif_opener

from .models import (
    AssignmentPresetCadence,
    AssignmentPresetWeekendMode,
    BirthDateChangeRequest,
    ChildProfile,
    FamilySettings,
    FeedbackReport,
    FeedbackStatus,
    GoalMode,
    PenaltyTemplate,
    Proposal,
    ProposalType,
    RequestStatus,
    Reward,
    SavingsGoal,
    Task,
    Theme,
)
from .net import parse_allowed_networks

register_heif_opener()

MAX_POINT_AMOUNT = 99999

PASSWORD_HELP = (
    _("At least 12 characters; cannot be similar to the username, commonly used, "
      "or entirely numeric.")
)


CONSTRAINED_DATE_INPUT_TYPES = {"date", "datetime-local", "time"}


class ConstrainedDateInput(forms.DateInput):
    """Keep native date controls inside stacked forms on narrow screens."""

    def render(self, name, value, attrs=None, renderer=None):
        return format_html(
            '<span class="date-input-shell">{}</span>',
            super().render(name, value, attrs, renderer),
        )


def _constrain_date_widget(widget):
    widget_type = str(widget.attrs.get("type") or getattr(widget, "input_type", ""))
    if widget_type not in CONSTRAINED_DATE_INPUT_TYPES:
        return
    if isinstance(widget, ConstrainedDateInput):
        return
    original_render = widget.render

    def render(name, value, attrs=None, renderer=None):
        return format_html(
            '<span class="date-input-shell">{}</span>',
            original_render(name, value, attrs, renderer),
        )

    widget.render = render


class StyledFormMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.label_suffix = ""
        self.required_css_class = "field-required"
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "field-control")
            _constrain_date_widget(field.widget)
            if isinstance(field, forms.IntegerField) and not isinstance(
                field.widget, forms.HiddenInput
            ):
                signed = field.min_value is None or field.min_value < 0
                field.widget.attrs.setdefault("inputmode", "numeric")
                field.widget.attrs.setdefault(
                    "maxlength", "6" if signed else "5"
                )


def validate_unique_parent_email(email, exclude_pk=None):
    normalized = email.strip().lower()
    query = get_user_model().objects.filter(email__iexact=normalized, is_active=True)
    if exclude_pk is not None:
        query = query.exclude(pk=exclude_pk)
    if query.exists():
        raise forms.ValidationError(_("This email address is already in use."))
    return normalized


class EmojiFormMixin(StyledFormMixin):
    empty_icon_by_default = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "icon" in self.fields:
            self.fields["icon"].widget = forms.TextInput(
                attrs={
                    "class": "field-control emoji-input",
                    "list": "emoji-options",
                    "maxlength": "8",
                    "placeholder": _("Choose an icon"),
                    "autocomplete": "off",
                }
            )
            self.fields["icon"].help_text = _("Choose an emoji or enter one using your device keyboard.")
            instance = getattr(self, "instance", None)
            if (
                self.empty_icon_by_default
                and not self.is_bound
                and (instance is None or instance.pk is None)
            ):
                self.initial["icon"] = ""

    def clean_icon(self):
        icon = self.cleaned_data["icon"].strip()
        if not icon or len(icon) > 8 or any(ord(char) < 32 for char in icon):
            raise forms.ValidationError(_("Choose one short emoji."))
        return icon


class ChildPinForm(StyledFormMixin, forms.Form):
    child_id = forms.IntegerField(widget=forms.HiddenInput)
    pin = forms.CharField(
        label="PIN",
        min_length=4,
        max_length=4,
        widget=forms.PasswordInput(
            attrs={
                "inputmode": "numeric",
                "pattern": "[0-9]*",
                "autocomplete": "one-time-code",
            }
        ),
    )

    def clean_pin(self):
        pin = self.cleaned_data["pin"]
        if not pin.isdigit():
            raise forms.ValidationError(_("The PIN must contain digits only."))
        return pin


class TaskForm(EmojiFormMixin, forms.ModelForm):
    empty_icon_by_default = True
    streak_enabled = forms.BooleanField(
        label=_("Add a consecutive-days bonus"),
        required=False,
        help_text=_(
            "Changing these settings starts a new streak. Leave this unchecked to disable the bonus."
        ),
    )
    streak_days = forms.IntegerField(
        label=_("Days in a row"),
        min_value=2,
        max_value=365,
        required=False,
    )
    streak_bonus = forms.IntegerField(
        label=_("Bonus points"),
        min_value=1,
        max_value=MAX_POINT_AMOUNT,
        required=False,
    )
    reward = forms.IntegerField(
        label=_("Points"),
        min_value=1,
        max_value=MAX_POINT_AMOUNT,
        error_messages={"min_value": _("Enter a positive point amount.")},
    )

    class Meta:
        model = Task
        fields = ["title", "reward", "icon"]
        labels = {"title": _("Task"), "reward": _("Points"), "icon": _("Icon")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        instance = self.instance
        if instance and instance.pk and not self.is_bound:
            self.initial["streak_enabled"] = instance.streak_days > 0
            self.initial["streak_days"] = instance.streak_days or None
            self.initial["streak_bonus"] = instance.streak_bonus or None

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("streak_enabled"):
            if not cleaned_data.get("streak_days"):
                self.add_error("streak_days", _("Enter how many consecutive days are required."))
            if not cleaned_data.get("streak_bonus"):
                self.add_error("streak_bonus", _("Enter the bonus point amount."))
        return cleaned_data

    def save(self, commit=True):
        task = super().save(commit=False)
        if self.cleaned_data.get("streak_enabled"):
            task.streak_days = self.cleaned_data["streak_days"]
            task.streak_bonus = self.cleaned_data["streak_bonus"]
        else:
            task.streak_days = 0
            task.streak_bonus = 0
        if commit:
            task.save()
            self.save_m2m()
        return task

    def clean_reward(self):
        reward = self.cleaned_data["reward"]
        if reward <= 0:
            raise forms.ValidationError(_("Enter a positive point amount."))
        return reward


class PenaltyForm(EmojiFormMixin, forms.ModelForm):
    empty_icon_by_default = True
    amount = forms.IntegerField(
        label=_("Points"),
        min_value=1,
        max_value=MAX_POINT_AMOUNT,
        error_messages={"min_value": _("Enter a positive point amount.")},
    )

    class Meta:
        model = PenaltyTemplate
        fields = ["title", "amount", "icon"]
        labels = {"title": _("Penalty"), "amount": _("Points"), "icon": _("Icon")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["amount"].widget.attrs["min"] = 1
        instance = getattr(self, "instance", None)
        if not self.is_bound and instance is not None and instance.pk and instance.amount:
            self.initial["amount"] = abs(instance.amount)

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount <= 0:
            raise forms.ValidationError(_("Enter a positive point amount."))
        return -amount


class RewardForm(EmojiFormMixin, forms.ModelForm):
    empty_icon_by_default = True
    cost = forms.IntegerField(
        label=_("Points"),
        min_value=1,
        max_value=MAX_POINT_AMOUNT,
        error_messages={"min_value": _("Enter a positive point amount.")},
    )

    class Meta:
        model = Reward
        fields = ["title", "cost", "icon"]
        labels = {"title": _("Reward"), "cost": _("Points"), "icon": _("Icon")}

    def clean_cost(self):
        cost = self.cleaned_data["cost"]
        if cost <= 0:
            raise forms.ValidationError(_("Enter a positive point amount."))
        return cost


class ProposalForm(EmojiFormMixin, forms.ModelForm):
    empty_icon_by_default = True
    suggested_cost = forms.IntegerField(
        label=_("Suggested point amount"),
        min_value=1,
        max_value=MAX_POINT_AMOUNT,
        required=False,
    )
    goal_mode = forms.ChoiceField(
        label=_("Choose how to save"),
        choices=GoalMode.choices,
        required=False,
        widget=forms.RadioSelect,
    )

    class Meta:
        model = Proposal
        fields = ["proposal_type", "title", "suggested_cost", "icon", "goal_mode"]
        labels = {
            "proposal_type": _("Type"),
            "title": _("Title"),
            "suggested_cost": _("Suggested point amount"),
            "icon": _("Icon"),
            "goal_mode": _("Choose how to save"),
        }

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("proposal_type") == ProposalType.GOAL:
            if cleaned.get("goal_mode") not in GoalMode.values:
                self.add_error("goal_mode", _("Choose how to save."))
        else:
            cleaned["goal_mode"] = None
        return cleaned


class GoalAmountForm(StyledFormMixin, forms.Form):
    amount = forms.IntegerField(
        label=_("Points to add"),
        min_value=1,
        max_value=MAX_POINT_AMOUNT,
        error_messages={"min_value": _("Enter a positive point amount.")},
    )


class SavingsGoalForm(EmojiFormMixin, forms.ModelForm):
    empty_icon_by_default = True
    target_amount = forms.IntegerField(
        label=_("Target amount"),
        min_value=1,
        max_value=MAX_POINT_AMOUNT,
        error_messages={"min_value": _("Enter a positive point amount.")},
    )

    class Meta:
        model = SavingsGoal
        fields = ["title", "target_amount", "icon"]
        labels = {
            "title": _("Goal title"),
            "target_amount": _("Target amount"),
            "icon": _("Icon"),
        }


class AdjustmentForm(StyledFormMixin, forms.Form):
    amount = forms.IntegerField(
        label=_("Change"),
        min_value=-MAX_POINT_AMOUNT,
        max_value=MAX_POINT_AMOUNT,
    )
    description = forms.CharField(label=_("Reason"), max_length=240)

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount == 0:
            raise forms.ValidationError(_("The point amount cannot be zero."))
        return amount


class ApplyPenaltyForm(StyledFormMixin, forms.Form):
    penalty_id = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(label=_("Reason"), max_length=240)


class AwardTasksForm(forms.Form):
    task_ids = forms.ModelMultipleChoiceField(
        label=_("Tasks"),
        queryset=Task.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        error_messages={"required": _("Choose at least one task.")},
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["task_ids"].queryset = Task.objects.filter(
            is_active=True,
            is_deleted=False,
        )


ASSIGNED_TASK_NOTE_MAX_LENGTH = 200
CHILD_CLAIM_NOTE_MAX_LENGTH = 200


class AssignTasksForm(forms.Form):
    task_ids = forms.ModelMultipleChoiceField(
        label=_("Tasks"),
        queryset=Task.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )
    custom_title = forms.CharField(
        label=_("Custom task"),
        max_length=120,
        required=False,
    )
    custom_points = forms.IntegerField(
        label=_("Points"),
        min_value=1,
        max_value=MAX_POINT_AMOUNT,
        required=False,
    )
    custom_note = forms.CharField(
        label=_("Note"),
        max_length=ASSIGNED_TASK_NOTE_MAX_LENGTH,
        required=False,
    )
    blocks_rewards = forms.BooleanField(
        label=_("Block reward purchases"),
        required=False,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["task_ids"].queryset = Task.objects.filter(
            is_active=True,
            is_deleted=False,
        )

    def clean(self):
        cleaned = super().clean()
        title = (cleaned.get("custom_title") or "").strip()
        points = cleaned.get("custom_points")
        if bool(title) != bool(points):
            raise forms.ValidationError(
                _("Enter both the custom task name and its point amount.")
            )
        if not cleaned.get("task_ids") and not title:
            raise forms.ValidationError(
                _("Choose at least one task or add a custom task.")
            )
        cleaned["custom_title"] = title
        task_notes = {}
        for task in cleaned.get("task_ids") or []:
            raw = self.data.get(f"task_note_{task.pk}", "")
            note = str(raw).strip()[:ASSIGNED_TASK_NOTE_MAX_LENGTH]
            if note:
                task_notes[task.pk] = note
        cleaned["task_notes"] = task_notes
        cleaned["custom_note"] = (cleaned.get("custom_note") or "").strip()[
            :ASSIGNED_TASK_NOTE_MAX_LENGTH
        ]
        if not title:
            cleaned["custom_note"] = ""
        return cleaned


WEEKDAY_CHOICES = (
    ("0", _("Mon")),
    ("1", _("Tue")),
    ("2", _("Wed")),
    ("3", _("Thu")),
    ("4", _("Fri")),
    ("5", _("Sat")),
    ("6", _("Sun")),
)


class SaveAssignmentPresetForm(AssignTasksForm):
    preset_name = forms.CharField(label=_("Set name"), max_length=80)
    cadence = forms.ChoiceField(
        label=_("Repeat"),
        choices=AssignmentPresetCadence.choices,
        initial=AssignmentPresetCadence.DAILY,
    )
    weekdays = forms.MultipleChoiceField(
        label=_("Weekdays"),
        choices=WEEKDAY_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    weekend_mode = forms.ChoiceField(
        label=_("Weekend days"),
        choices=AssignmentPresetWeekendMode.choices,
        initial=AssignmentPresetWeekendMode.BOTH,
        required=False,
    )
    weekly_weekday = forms.TypedChoiceField(
        label=_("Weekday"),
        choices=WEEKDAY_CHOICES,
        coerce=int,
        required=False,
        empty_value=None,
    )
    run_at = forms.TimeField(
        label=_("Send at"),
        required=False,
        input_formats=["%H:%M", "%H:%M:%S"],
    )

    def clean(self):
        cleaned = super().clean()
        cadence = cleaned.get("cadence") or AssignmentPresetCadence.DAILY
        weekdays = cleaned.get("weekdays") or []
        weekday_mask = 0
        for value in weekdays:
            weekday_mask |= 1 << int(value)
        cleaned["weekday_mask"] = weekday_mask
        if cadence == AssignmentPresetCadence.WEEKDAYS and not weekday_mask:
            raise forms.ValidationError(_("Choose at least one weekday."))
        if cadence == AssignmentPresetCadence.WEEKLY:
            if cleaned.get("weekly_weekday") is None:
                raise forms.ValidationError(_("Choose a weekday for the weekly set."))
        else:
            cleaned["weekly_weekday"] = None
        if cadence != AssignmentPresetCadence.WEEKEND:
            cleaned["weekend_mode"] = AssignmentPresetWeekendMode.BOTH
        elif not cleaned.get("weekend_mode"):
            cleaned["weekend_mode"] = AssignmentPresetWeekendMode.BOTH
        if cleaned.get("run_at") is None:
            from datetime import time as dt_time

            cleaned["run_at"] = dt_time(7, 0)
        cleaned["preset_name"] = (cleaned.get("preset_name") or "").strip()
        if not cleaned["preset_name"]:
            raise forms.ValidationError(_("Enter a name for this saved set."))
        return cleaned


class AssignPenaltiesForm(forms.Form):
    penalty_ids = forms.ModelMultipleChoiceField(
        label=_("Penalties"),
        queryset=PenaltyTemplate.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        error_messages={"required": _("Choose at least one penalty.")},
    )
    reason = forms.CharField(
        label=_("Shared reason"),
        max_length=240,
        required=False,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["penalty_ids"].queryset = PenaltyTemplate.objects.filter(
            is_active=True,
            is_deleted=False,
        )


class RejectForm(StyledFormMixin, forms.Form):
    reason = forms.CharField(label=_("Rejection reason"), max_length=500)


class TaskDecisionCommentForm(StyledFormMixin, forms.Form):
    reason = forms.CharField(
        label=_("Comment (optional)"),
        max_length=500,
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class ApprovalCostForm(StyledFormMixin, forms.Form):
    final_cost = forms.IntegerField(
        label=_("Final point amount"),
        min_value=1,
        max_value=MAX_POINT_AMOUNT,
    )


class MinBalanceForm(StyledFormMixin, forms.Form):
    min_balance = forms.IntegerField(
        label=_("Minimum allowed balance"),
        min_value=-MAX_POINT_AMOUNT,
        max_value=0,
    )


class ThemeForm(StyledFormMixin, forms.Form):
    theme = forms.ChoiceField(
        label=_("Theme"),
        choices=Theme.choices,
        widget=forms.RadioSelect,
    )
    randomize_theme_daily = forms.BooleanField(
        label=_("Change my theme randomly every day"),
        help_text=_("A different theme will be selected automatically once a day."),
        required=False,
    )


class FirstThemeForm(StyledFormMixin, forms.Form):
    theme = forms.ChoiceField(
        label=_("Choose your world"),
        choices=[
            (Theme.MAGIC_ACADEMY, _("Magic Academy")),
            (Theme.BLOCK_WORLD, _("Block World")),
            (Theme.HERO_HQ, _("Superhero HQ")),
            (Theme.ART_STUDIO, _("Art Studio")),
            (Theme.PANDA_PET, _("Panda World")),
            (Theme.BLOCKVILLE, _("Blockville World")),
        ],
        widget=forms.RadioSelect,
    )


class ChangePinForm(StyledFormMixin, forms.Form):
    current_pin = forms.CharField(
        label=_("Current PIN"),
        min_length=4,
        max_length=4,
        widget=forms.PasswordInput(attrs={"inputmode": "numeric", "pattern": "[0-9]*"}),
    )
    new_pin = forms.CharField(
        label=_("New PIN"),
        min_length=4,
        max_length=4,
        widget=forms.PasswordInput(attrs={"inputmode": "numeric", "pattern": "[0-9]*"}),
    )
    confirm_pin = forms.CharField(
        label=_("Repeat new PIN"),
        min_length=4,
        max_length=4,
        widget=forms.PasswordInput(attrs={"inputmode": "numeric", "pattern": "[0-9]*"}),
    )

    def clean(self):
        cleaned = super().clean()
        for field_name in ("current_pin", "new_pin", "confirm_pin"):
            value = cleaned.get(field_name, "")
            if value and not value.isdigit():
                self.add_error(field_name, _("The PIN must contain digits only."))
        if cleaned.get("new_pin") != cleaned.get("confirm_pin"):
            self.add_error("confirm_pin", _("The new PINs do not match."))
        return cleaned


class AvatarForm(StyledFormMixin, forms.Form):
    avatar = forms.ImageField(
        label=_("New avatar"),
        widget=forms.ClearableFileInput(
            attrs={"accept": "image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif"}
        ),
    )

    def clean_avatar(self):
        avatar = self.cleaned_data["avatar"]
        if avatar.size > 5 * 1024 * 1024:
            raise forms.ValidationError(_("The image cannot be larger than 5 MB."))
        image_format = getattr(getattr(avatar, "image", None), "format", "")
        if image_format not in {"JPEG", "PNG", "WEBP", "HEIF", "HEIC"}:
            raise forms.ValidationError(_("Use a JPEG, PNG, WebP, HEIC, or HEIF image."))
        return avatar


class TaskEvidenceForm(StyledFormMixin, forms.Form):
    proof = forms.ImageField(
        label=_("Task photo"),
        required=False,
        widget=forms.FileInput(
            attrs={
                "accept": "image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif",
                "data-evidence-input": "",
            }
        ),
    )
    remove_evidence = forms.BooleanField(required=False, widget=forms.HiddenInput)
    child_note = forms.CharField(
        label=_("What I did"),
        max_length=CHILD_CLAIM_NOTE_MAX_LENGTH,
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "field-control child-claim-note",
                "rows": 2,
                "maxlength": str(CHILD_CLAIM_NOTE_MAX_LENGTH),
                "enterkeyhint": "done",
                "autocomplete": "off",
                "placeholder": _("Optional — a short note for your parents"),
            }
        ),
    )

    def clean_proof(self):
        proof = self.cleaned_data.get("proof")
        if proof is None:
            return None
        if proof.size > 12 * 1024 * 1024:
            raise forms.ValidationError(_("The image cannot be larger than 12 MB."))
        image_format = getattr(getattr(proof, "image", None), "format", "")
        if image_format not in {"JPEG", "PNG", "WEBP", "HEIF", "HEIC"}:
            raise forms.ValidationError(_("Use a JPEG, PNG, WebP, HEIC, or HEIF image."))
        return proof

    def clean_child_note(self):
        return (self.cleaned_data.get("child_note") or "").strip()[:CHILD_CLAIM_NOTE_MAX_LENGTH]


class FeedbackReportForm(StyledFormMixin, forms.ModelForm):
    screenshot = forms.ImageField(
        label=_("Screenshot"),
        required=False,
        widget=forms.FileInput(
            attrs={
                "accept": "image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif",
            }
        ),
    )

    class Meta:
        model = FeedbackReport
        fields = ["report_type", "description", "screenshot"]
        labels = {
            "report_type": _("Type"),
            "description": _("Description"),
            "screenshot": _("Screenshot"),
        }
        widgets = {
            "description": forms.Textarea(
                attrs={"rows": 5, "maxlength": 2000}
            )
        }

    def clean_description(self):
        description = self.cleaned_data["description"].strip()
        if len(description) < 5:
            raise forms.ValidationError(
                _("Describe the problem or suggestion in a little more detail.")
            )
        return description

    def clean_screenshot(self):
        screenshot = self.cleaned_data.get("screenshot")
        if screenshot is None:
            return None
        if screenshot.size > 12 * 1024 * 1024:
            raise forms.ValidationError(_("The image cannot be larger than 12 MB."))
        image_format = getattr(getattr(screenshot, "image", None), "format", "")
        if image_format not in {"JPEG", "PNG", "WEBP", "HEIF", "HEIC"}:
            raise forms.ValidationError(_("Use a JPEG, PNG, WebP, HEIC, or HEIF image."))
        return screenshot


class FeedbackStatusForm(StyledFormMixin, forms.Form):
    status = forms.ChoiceField(
        label=_("Status"),
        choices=FeedbackStatus.choices,
    )


class FamilyPreferencesForm(StyledFormMixin, forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["lottery_ticket_cost"].widget.attrs.update(
            {"min": 1, "max": 10000}
        )
        self.fields["lottery_weekly_limit"].widget.attrs.update(
            {"min": 1, "max": 100}
        )

    class Meta:
        model = FamilySettings
        fields = [
            "family_name",
            "photo_bonus_points",
            "birthday_points",
            "lottery_enabled",
            "lottery_ticket_cost",
            "lottery_weekly_limit",
            "evidence_retention_days",
            "feedback_screenshot_retention_days",
        ]
        labels = {
            "family_name": _("Family name"),
            "photo_bonus_points": _("Points for a task photo"),
            "birthday_points": _("Birthday points"),
            "lottery_enabled": _("Enable surprise cards"),
            "lottery_ticket_cost": _("Surprise card price"),
            "lottery_weekly_limit": _("Weekly card limit"),
            "evidence_retention_days": _("Keep task photos for"),
            "feedback_screenshot_retention_days": _("Keep feedback images for"),
        }
        help_texts = {
            "family_name": _("Shown in family-facing headings and messages."),
            "photo_bonus_points": _(
                "Use 0 to disable the photo bonus. The value is captured when a task is submitted."
            ),
            "birthday_points": _(
                "Each child receives this many points once a year on their birthday. Use 0 to disable birthday gifts."
            ),
            "lottery_enabled": _(
                "Turn surprise cards on or off for every child."
            ),
            "lottery_ticket_cost": _(
                "The new price is used for every future card purchase."
            ),
            "lottery_weekly_limit": _(
                "The limit resets every Monday for each child. The default is 3."
            ),
            "evidence_retention_days": _(
                "Pending and revision-requested task photos are never removed."
            ),
            "feedback_screenshot_retention_days": _(
                "Only screenshots from resolved feedback are removed automatically."
            ),
        }


class NetworkAccessForm(StyledFormMixin, forms.ModelForm):
    current_password = forms.CharField(
        label=_("Your account password"),
        widget=forms.PasswordInput(render_value=False),
        help_text=_("Required before changing network access."),
    )

    def __init__(self, *args, current_ip="", **kwargs):
        super().__init__(*args, **kwargs)
        self.current_ip = current_ip

    class Meta:
        model = FamilySettings
        fields = ["network_access_mode", "allowed_networks"]
        labels = {
            "network_access_mode": _("Network access"),
            "allowed_networks": _("Allowed IP addresses and networks"),
        }
        help_texts = {
            "network_access_mode": _(
                "IP restrictions are optional and add another layer on top of device pairing."
            ),
            "allowed_networks": _(
                "Enter one IPv4, IPv6, or CIDR network per line."
            ),
        }
        widgets = {"allowed_networks": forms.Textarea(attrs={"rows": 5})}

    def clean_allowed_networks(self):
        value = self.cleaned_data["allowed_networks"].strip()
        networks, errors = parse_allowed_networks(value)
        mode = self.cleaned_data.get("network_access_mode")
        if errors:
            raise forms.ValidationError(
                _("Invalid IP address or network: %(value)s")
                % {"value": errors[0]}
            )
        if mode != FamilySettings.NetworkAccessMode.OPEN and not networks:
            raise forms.ValidationError(
                _("Add at least one allowed IP address or network.")
            )
        if mode == FamilySettings.NetworkAccessMode.ALL:
            import ipaddress

            try:
                current = ipaddress.ip_address(self.current_ip)
            except ValueError as exc:
                raise forms.ValidationError(
                    _("The current IP address could not be verified.")
                ) from exc
            if not any(current in network for network in networks):
                raise forms.ValidationError(
                    _("Include your current IP address before restricting all access.")
                )
        return "\n".join(str(network) for network in networks)


class BackupSettingsForm(StyledFormMixin, forms.Form):
    provider = forms.ChoiceField(
        label=_("Storage provider"),
        choices=[
            ("backblaze_s3", _("Backblaze B2 (recommended)")),
            ("s3", _("S3-compatible storage")),
        ],
    )
    endpoint = forms.CharField(
        label=_("S3 endpoint"),
        max_length=255,
        help_text=_("For example: s3.eu-central-003.backblazeb2.com"),
    )
    bucket = forms.CharField(label=_("Bucket name"), max_length=128)
    region = forms.CharField(
        label=_("Region"),
        max_length=64,
        required=False,
        help_text=_("Optional for providers that do not require a region."),
    )
    access_key_id = forms.CharField(label=_("Application key ID"), max_length=255)
    secret_access_key = forms.CharField(
        label=_("Application key"),
        max_length=512,
        widget=forms.PasswordInput(render_value=False),
    )
    current_password = forms.CharField(
        label=_("Your account password"),
        widget=forms.PasswordInput(render_value=False),
        help_text=_("Required before changing backup credentials."),
    )

    def clean_endpoint(self):
        return self.cleaned_data["endpoint"].strip().removeprefix("https://").rstrip("/")

    def clean_bucket(self):
        bucket = self.cleaned_data["bucket"].strip().strip("/")
        if "/" in bucket or any(character.isspace() for character in bucket):
            raise forms.ValidationError(_("Enter a valid bucket name."))
        return bucket


class SmtpSettingsForm(StyledFormMixin, forms.Form):
    enabled = forms.BooleanField(label=_("Enable email"), required=False)
    host = forms.CharField(label=_("SMTP server"), max_length=255)
    port = forms.IntegerField(label=_("SMTP port"), min_value=1, max_value=65535)
    security = forms.ChoiceField(
        label=_("Encryption"),
        choices=[
            ("tls", _("STARTTLS")),
            ("ssl", _("SSL/TLS")),
            ("none", _("None")),
        ],
    )
    username = forms.CharField(label=_("SMTP username"), max_length=255)
    password = forms.CharField(
        label=_("SMTP password"),
        max_length=512,
        widget=forms.PasswordInput(render_value=False),
        help_text=_("Enter the SMTP password again whenever you save these settings."),
    )
    from_email = forms.EmailField(label=_("Sender email address"))
    feedback_email = forms.EmailField(label=_("Feedback recipient email address"))
    current_password = forms.CharField(
        label=_("Your account password"),
        widget=forms.PasswordInput(render_value=False),
        help_text=_("Required before changing sensitive email settings."),
    )


class BirthDateForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = ChildProfile
        fields = ["birth_date"]
        labels = {"birth_date": _("Birthday")}
        widgets = {
            "birth_date": ConstrainedDateInput(
                format="%Y-%m-%d", attrs={"type": "date"}
            )
        }
        help_texts = {
            "birth_date": _("Used only to award the yearly birthday gift.")
        }


class PointGiftForm(StyledFormMixin, forms.Form):
    recipient = forms.ModelChoiceField(
        queryset=ChildProfile.objects.none(),
        label=_("Recipient"),
    )
    amount = forms.IntegerField(
        label=_("Points to give"),
        min_value=1,
        max_value=MAX_POINT_AMOUNT,
    )

    def __init__(self, *args, sender, **kwargs):
        super().__init__(*args, **kwargs)
        self.sender = sender
        self.fields["recipient"].queryset = ChildProfile.objects.filter(
            is_active=True
        ).exclude(pk=sender.pk)

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        available = max(self.sender.balance, 0)
        if amount > available:
            raise forms.ValidationError(
                _("You can give only points you have already earned.")
            )
        return amount


class ParentAccountForm(StyledFormMixin, UserCreationForm):
    email = forms.EmailField(label=_("Email address"))

    class Meta:
        model = get_user_model()
        fields = ("username", "email")
        labels = {"username": _("Username"), "email": _("Email address")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].help_text = (
            _("Up to 150 characters. Letters, numbers, and @ . + - _ are allowed.")
        )
        self.fields["password1"].label = _("Password")
        self.fields["password1"].help_text = PASSWORD_HELP
        self.fields["password2"].label = _("Repeat password")
        self.fields["password2"].help_text = _("Enter the same password again.")

    def clean_email(self):
        return validate_unique_parent_email(self.cleaned_data["email"])


class InitialSetupForm(ParentAccountForm):
    setup_token = forms.CharField(
        label=_("Setup code"),
        widget=forms.PasswordInput(render_value=False),
        help_text=_("Enter the setup code configured for this installation."),
    )
    family_name = forms.CharField(label=_("Family name"), max_length=80)
    default_language = forms.ChoiceField(
        label=_("Default language"),
        choices=[
            ("en", "English"),
            ("lt", "Lietuvių"),
            ("de", "Deutsch"),
            ("pt-br", "Português (Brasil)"),
        ],
    )
    timezone_name = forms.ChoiceField(label=_("Time zone"))
    configure_smtp = forms.BooleanField(label=_("Configure email now"), required=False)
    smtp_host = forms.CharField(label=_("SMTP server"), max_length=255, required=False)
    smtp_port = forms.IntegerField(label=_("SMTP port"), min_value=1, max_value=65535, required=False)
    smtp_security = forms.ChoiceField(label=_("Encryption"), choices=[("tls", "STARTTLS"), ("ssl", "SSL/TLS"), ("none", "None")], required=False)
    smtp_username = forms.CharField(label=_("SMTP username"), max_length=255, required=False)
    smtp_password = forms.CharField(label=_("SMTP password"), max_length=512, required=False, widget=forms.PasswordInput(render_value=False))
    smtp_from_email = forms.EmailField(label=_("Sender email address"), required=False)
    smtp_feedback_email = forms.EmailField(label=_("Feedback recipient email address"), required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        zones = sorted(available_timezones())
        self.fields["timezone_name"].choices = [(zone, zone) for zone in zones]
        self.fields["timezone_name"].initial = "Europe/Vilnius"

    def clean_family_name(self):
        value = self.cleaned_data["family_name"].strip()
        if not value:
            raise forms.ValidationError(_("The family name is required."))
        return value

    def clean_timezone_name(self):
        value = self.cleaned_data["timezone_name"]
        try:
            ZoneInfo(value)
        except ValueError as exc:
            raise forms.ValidationError(_("Choose a valid time zone.")) from exc
        return value

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("configure_smtp"):
            for name in ("smtp_host", "smtp_port", "smtp_security", "smtp_username", "smtp_password", "smtp_from_email", "smtp_feedback_email"):
                if not cleaned.get(name):
                    self.add_error(name, _("This field is required when email is enabled."))
        return cleaned


class ParentEditForm(StyledFormMixin, forms.Form):
    username = forms.CharField(label=_("Username"), max_length=150)
    email = forms.EmailField(
        label=_("Email address"),
        help_text=_("The password reset link will be sent to this address."),
    )
    new_password = forms.CharField(
        label=_("New password"),
        required=False,
        widget=forms.PasswordInput(),
        help_text=format_lazy(
            "{} {}",
            PASSWORD_HELP,
            _("Leave blank to keep the current password."),
        ),
    )
    confirm_password = forms.CharField(
        label=_("Repeat new password"),
        required=False,
        widget=forms.PasswordInput(),
    )

    def __init__(self, *args, account, actor, **kwargs):
        self.account = account
        self.actor = actor
        kwargs.setdefault("initial", {"username": account.username, "email": account.email})
        super().__init__(*args, **kwargs)

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        if (
            get_user_model()
            .objects.filter(username__iexact=username)
            .exclude(pk=self.account.pk)
            .exists()
        ):
            raise forms.ValidationError(_("This username is already in use."))
        return username

    def clean_email(self):
        return validate_unique_parent_email(
            self.cleaned_data["email"],
            exclude_pk=self.account.pk,
        )

    def clean(self):
        cleaned = super().clean()
        if self.account.is_staff and self.actor is not None and not self.actor.is_staff:
            self.add_error(
                None,
                _("Only a parent administrator can manage an administrator account."),
            )
        password = cleaned.get("new_password", "")
        confirmation = cleaned.get("confirm_password", "")
        if password != confirmation:
            self.add_error("confirm_password", _("The passwords do not match."))
        if password:
            try:
                password_validation.validate_password(password, user=self.account)
            except ValidationError:
                self.add_error("new_password", _("The password does not meet the security requirements."))
        return cleaned

    def save(self):
        self.account.username = self.cleaned_data["username"]
        self.account.email = self.cleaned_data["email"]
        if self.cleaned_data["new_password"]:
            self.account.set_password(self.cleaned_data["new_password"])
        self.account.save()
        return self.account


class ParentPasswordResetForm(StyledFormMixin, PasswordResetForm):
    email = forms.EmailField(
        label=_("Email address"),
        max_length=254,
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
    )


class ParentSetPasswordForm(StyledFormMixin, SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["new_password1"].label = _("New password")
        self.fields["new_password1"].help_text = PASSWORD_HELP
        self.fields["new_password2"].label = _("Repeat new password")
        self.fields["new_password2"].help_text = _("Enter the same password again.")


class ChildAccountForm(StyledFormMixin, forms.Form):
    name = forms.CharField(label=_("Child's name"), max_length=80)
    vocative_name = forms.CharField(
        label=_("Vocative name"),
        max_length=80,
        required=False,
        help_text=_("Used in Lithuanian greetings. Leave blank to generate it automatically."),
    )
    pin = forms.CharField(
        label="PIN",
        min_length=4,
        max_length=4,
        widget=forms.PasswordInput(attrs={"inputmode": "numeric", "pattern": "[0-9]*"}),
    )
    confirm_pin = forms.CharField(
        label=_("Repeat PIN"),
        min_length=4,
        max_length=4,
        widget=forms.PasswordInput(attrs={"inputmode": "numeric", "pattern": "[0-9]*"}),
    )
    min_balance = forms.IntegerField(
        label=_("Initial credit"),
        min_value=-MAX_POINT_AMOUNT,
        max_value=0,
        required=False,
    )

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if ChildProfile.objects.filter(name__iexact=name).exists():
            raise forms.ValidationError(_("A child profile with this name already exists."))
        return name

    def clean(self):
        cleaned = super().clean()
        pin = cleaned.get("pin", "")
        if pin and not pin.isdigit():
            self.add_error("pin", _("The PIN must contain digits only."))
        if cleaned.get("pin") != cleaned.get("confirm_pin"):
            self.add_error("confirm_pin", _("The PINs do not match."))
        return cleaned

    def save(self):
        settings = FamilySettings.load()
        child = ChildProfile(
            name=self.cleaned_data["name"],
            vocative_name=self.cleaned_data["vocative_name"].strip(),
            theme=Theme.NEUTRAL,
            theme_selected=False,
            min_balance=(
                self.cleaned_data["min_balance"]
                if self.cleaned_data["min_balance"] is not None
                else settings.default_min_balance
            ),
        )
        child.set_pin(self.cleaned_data["pin"])
        child.save()
        return child


class ChildEditForm(StyledFormMixin, forms.Form):
    name = forms.CharField(label=_("Child's name"), max_length=80)
    vocative_name = forms.CharField(
        label=_("Vocative name"),
        max_length=80,
        required=False,
        help_text=_("Used in Lithuanian greetings. Leave blank to generate it automatically."),
    )
    min_balance = forms.IntegerField(
        label=_("Credit"), min_value=-MAX_POINT_AMOUNT, max_value=0
    )
    lottery_enabled = forms.BooleanField(
        label=_("Enable surprise cards"),
        required=False,
        help_text=_(
            "The family-wide surprise card switch must also be enabled."
        ),
    )
    birth_date = forms.DateField(
        label=_("Birthday"),
        required=False,
        widget=ConstrainedDateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        help_text=_("Parents may change this date without an additional approval."),
    )
    new_pin = forms.CharField(
        label=_("New PIN"),
        min_length=4,
        max_length=4,
        required=False,
        widget=forms.PasswordInput(attrs={"inputmode": "numeric", "pattern": "[0-9]*"}),
        help_text=_("Leave blank to keep the current PIN."),
    )
    confirm_pin = forms.CharField(
        label=_("Repeat new PIN"),
        min_length=4,
        max_length=4,
        required=False,
        widget=forms.PasswordInput(attrs={"inputmode": "numeric", "pattern": "[0-9]*"}),
    )

    def __init__(self, *args, child, **kwargs):
        self.child = child
        kwargs.setdefault(
            "initial",
            {
                "name": child.name,
                "vocative_name": child.vocative_name,
                "min_balance": child.min_balance,
                "lottery_enabled": child.lottery_enabled,
                "birth_date": child.birth_date,
            },
        )
        super().__init__(*args, **kwargs)

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if ChildProfile.objects.filter(name__iexact=name).exclude(pk=self.child.pk).exists():
            raise forms.ValidationError(_("This child name is already in use."))
        return name

    def clean(self):
        cleaned = super().clean()
        pin = cleaned.get("new_pin", "")
        if pin and not pin.isdigit():
            self.add_error("new_pin", _("The PIN must contain digits only."))
        if pin != cleaned.get("confirm_pin", ""):
            self.add_error("confirm_pin", _("The PINs do not match."))
        return cleaned

    def save(self, *, actor):
        previous_birth_date = self.child.birth_date
        requested_birth_date = self.cleaned_data["birth_date"]
        self.child.name = self.cleaned_data["name"]
        self.child.vocative_name = self.cleaned_data["vocative_name"].strip()
        self.child.min_balance = self.cleaned_data["min_balance"]
        self.child.lottery_enabled = self.cleaned_data["lottery_enabled"]
        update_fields = ["name", "vocative_name", "min_balance", "lottery_enabled"]
        if requested_birth_date != previous_birth_date:
            self.child.birth_date = requested_birth_date
            self.child.birth_date_initialized = True
            update_fields.extend(["birth_date", "birth_date_initialized"])
        if self.cleaned_data["new_pin"]:
            self.child.set_pin(self.cleaned_data["new_pin"])
            update_fields.append("pin_hash")
        self.child.save(update_fields=update_fields)
        if requested_birth_date != previous_birth_date:
            BirthDateChangeRequest.objects.filter(
                child=self.child,
                status=RequestStatus.PENDING,
            ).update(
                status=RequestStatus.REJECTED,
                decided_by=actor,
                decided_at=timezone.now(),
            )
            BirthDateChangeRequest.objects.create(
                child=self.child,
                previous_birth_date=previous_birth_date,
                requested_birth_date=requested_birth_date,
                status=RequestStatus.APPROVED,
                decided_by=actor,
                decided_at=timezone.now(),
            )
        return self.child


class CaregiverInviteForm(StyledFormMixin, forms.Form):
    label = forms.CharField(label=_("Guest name"), max_length=80)
    children = forms.ModelMultipleChoiceField(
        label=_("Children"),
        queryset=ChildProfile.objects.none(),
        widget=forms.CheckboxSelectMultiple,
    )
    access_until = forms.DateField(
        label=_("Access valid until"),
        widget=ConstrainedDateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    email = forms.EmailField(
        label=_("Email"),
        required=False,
        help_text=_("Optional. Used only when email sending is enabled."),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["children"].queryset = ChildProfile.objects.filter(is_active=True)

    def clean_access_until(self):
        access_until = self.cleaned_data["access_until"]
        if access_until < timezone.localdate():
            raise forms.ValidationError(_("Choose today or a future date."))
        return access_until

    def clean_children(self):
        children = self.cleaned_data["children"]
        if not children:
            raise forms.ValidationError(_("Select at least one child."))
        return children


class CaregiverCreatePinForm(StyledFormMixin, forms.Form):
    pin = forms.CharField(
        label=_("Create PIN"),
        min_length=4,
        max_length=4,
        widget=forms.PasswordInput(
            attrs={
                "inputmode": "numeric",
                "pattern": "[0-9]*",
                "autocomplete": "new-password",
            }
        ),
    )
    confirm_pin = forms.CharField(
        label=_("Repeat PIN"),
        min_length=4,
        max_length=4,
        widget=forms.PasswordInput(
            attrs={
                "inputmode": "numeric",
                "pattern": "[0-9]*",
                "autocomplete": "new-password",
            }
        ),
    )

    def clean_pin(self):
        pin = self.cleaned_data["pin"]
        if not pin.isdigit():
            raise forms.ValidationError(_("The PIN must contain digits only."))
        return pin

    def clean(self):
        cleaned = super().clean()
        pin = cleaned.get("pin")
        confirm = cleaned.get("confirm_pin")
        if pin and confirm and pin != confirm:
            self.add_error("confirm_pin", _("The PINs do not match."))
        return cleaned


class CaregiverPinForm(StyledFormMixin, forms.Form):
    pin = forms.CharField(
        label="PIN",
        min_length=4,
        max_length=4,
        widget=forms.PasswordInput(
            attrs={
                "inputmode": "numeric",
                "pattern": "[0-9]*",
                "autocomplete": "one-time-code",
            }
        ),
    )

    def clean_pin(self):
        pin = self.cleaned_data["pin"]
        if not pin.isdigit():
            raise forms.ValidationError(_("The PIN must contain digits only."))
        return pin
