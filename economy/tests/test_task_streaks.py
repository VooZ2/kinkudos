from datetime import date, datetime, timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from economy.forms import TaskForm
from economy.models import (
    ChildProfile,
    LedgerKind,
    Task,
    TaskStreakBonus,
    TaskStreakDay,
)
from economy.services import (
    approve_task_claim,
    assign_tasks,
    complete_assigned_task,
    record_task_streak_completion,
    submit_task,
    task_streak_progress,
)


class TaskStreakServiceTests(TestCase):
    def setUp(self):
        self.parent = get_user_model().objects.create_user(
            "parent",
            password="Very-safe-pass-123!",
        )
        self.child = ChildProfile.objects.create(name="Child", theme_selected=True)
        self.task = Task.objects.create(
            title="Exercise",
            reward=150,
            streak_days=3,
            streak_bonus=1000,
        )

    def record_day(self, completed_on, *, required=3, bonus=1000):
        return record_task_streak_completion(
            child=self.child,
            task=self.task,
            completed_on=completed_on,
            required_days=required,
            bonus_points=bonus,
            actor=self.parent,
        )

    def test_bonus_is_awarded_once_for_each_full_streak_cycle(self):
        bonus_entries = []
        for day_number in range(1, 7):
            bonus_entries.extend(self.record_day(date(2026, 1, day_number)))

        self.assertEqual(len(bonus_entries), 2)
        self.assertEqual(
            [entry.delta for entry in bonus_entries],
            [1000, 1000],
        )
        self.assertEqual(
            self.child.ledger_entries.filter(kind=LedgerKind.STREAK_BONUS).count(),
            2,
        )
        self.assertEqual(TaskStreakBonus.objects.count(), 2)

        self.record_day(date(2026, 1, 7))
        progress = task_streak_progress(
            child=self.child,
            tasks=[self.task],
            current_date=date(2026, 1, 7),
        )
        self.assertEqual(progress, {self.task.pk: 1})

    def test_duplicate_completion_on_one_day_counts_only_once(self):
        completed_on = date(2026, 1, 1)

        self.assertEqual(self.record_day(completed_on), [])
        self.assertEqual(self.record_day(completed_on), [])

        self.assertEqual(
            TaskStreakDay.objects.filter(
                child=self.child,
                task=self.task,
                completed_on=completed_on,
            ).count(),
            1,
        )
        self.assertFalse(self.child.ledger_entries.exists())

    def test_a_missed_calendar_day_resets_the_streak(self):
        for day_number in (1, 2, 4, 5):
            self.record_day(date(2026, 1, day_number))
        self.assertFalse(self.child.ledger_entries.exists())

        bonus_entries = self.record_day(date(2026, 1, 6))

        self.assertEqual(len(bonus_entries), 1)
        self.assertEqual(bonus_entries[0].delta, 1000)

    def test_late_approval_can_complete_an_earlier_streak_gap(self):
        self.record_day(date(2026, 1, 1))
        self.record_day(date(2026, 1, 3))
        self.assertFalse(self.child.ledger_entries.exists())

        bonus_entries = self.record_day(date(2026, 1, 2))

        self.assertEqual(len(bonus_entries), 1)
        self.assertEqual(bonus_entries[0].description, "Streak bonus: Exercise (3 days)")

    def test_changed_rule_starts_a_new_streak(self):
        self.record_day(date(2026, 1, 1), required=3, bonus=100)
        self.record_day(date(2026, 1, 2), required=3, bonus=100)
        self.record_day(date(2026, 1, 3), required=2, bonus=200)
        self.assertFalse(self.child.ledger_entries.exists())

        bonus_entries = self.record_day(date(2026, 1, 4), required=2, bonus=200)

        self.assertEqual([entry.delta for entry in bonus_entries], [200])

    def test_task_progress_shows_the_current_partial_cycle(self):
        today = date(2026, 1, 6)
        self.record_day(today.replace(day=4))
        self.record_day(today.replace(day=5))

        progress = task_streak_progress(
            child=self.child,
            tasks=[self.task],
            current_date=today,
        )

        self.assertEqual(progress, {self.task.pk: 2})

    def test_task_progress_expires_after_a_missed_day(self):
        self.record_day(date(2026, 1, 3))

        progress = task_streak_progress(
            child=self.child,
            tasks=[self.task],
            current_date=date(2026, 1, 5),
        )

        self.assertEqual(progress, {self.task.pk: 0})

    def test_claim_snapshots_rule_and_uses_submission_date(self):
        self.record_day(date(2026, 1, 1))
        self.record_day(date(2026, 1, 2))
        claim = submit_task(child=self.child, task=self.task)
        submitted_at = timezone.make_aware(datetime(2026, 1, 3, 19, 30))
        type(claim).objects.filter(pk=claim.pk).update(submitted_at=submitted_at)
        self.task.title = "Workout"
        self.task.streak_days = 5
        self.task.streak_bonus = 300
        self.task.save(update_fields=["title", "streak_days", "streak_bonus"])

        approve_task_claim(claim=claim, actor=self.parent)

        streak_day = TaskStreakDay.objects.get(
            child=self.child,
            task=self.task,
            completed_on=timezone.localdate(submitted_at),
        )
        self.assertEqual(streak_day.completed_on, timezone.localdate(submitted_at))
        self.assertEqual(streak_day.required_days, 3)
        self.assertEqual(streak_day.bonus_points, 1000)
        bonus_entry = self.child.ledger_entries.get(kind=LedgerKind.STREAK_BONUS)
        self.assertEqual(bonus_entry.description, "Streak bonus: Exercise (3 days)")

    def test_assigned_task_snapshots_rule_at_assignment(self):
        batch = assign_tasks(child=self.child, actor=self.parent, tasks=[self.task])
        assigned_task = batch.items.get(task=self.task)
        self.task.streak_days = 5
        self.task.streak_bonus = 300
        self.task.save(update_fields=["streak_days", "streak_bonus"])

        self.assertEqual(assigned_task.streak_days_snapshot, 3)
        self.assertEqual(assigned_task.streak_bonus_snapshot, 1000)

    def test_assigned_task_completion_records_its_snapshotted_streak_rule(self):
        batch = assign_tasks(child=self.child, actor=self.parent, tasks=[self.task])
        assigned_task = batch.items.get(task=self.task)
        self.task.streak_days = 5
        self.task.streak_bonus = 300
        self.task.save(update_fields=["streak_days", "streak_bonus"])

        complete_assigned_task(assigned_task=assigned_task, child=self.child)

        streak_day = TaskStreakDay.objects.get(child=self.child, task=self.task)
        self.assertEqual(streak_day.completed_on, timezone.localdate())
        self.assertEqual(streak_day.required_days, 3)
        self.assertEqual(streak_day.bonus_points, 1000)


class TaskStreakFormTests(TestCase):
    def test_task_form_saves_enabled_streak_settings(self):
        form = TaskForm(
            {
                "title": "Exercise",
                "reward": 150,
                "icon": "🏃",
                "streak_enabled": "on",
                "streak_days": 5,
                "streak_bonus": 1000,
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        task = form.save()
        self.assertEqual(task.streak_days, 5)
        self.assertEqual(task.streak_bonus, 1000)

    def test_enabled_streak_requires_both_values(self):
        form = TaskForm(
            {
                "title": "Exercise",
                "reward": 150,
                "icon": "🏃",
                "streak_enabled": "on",
                "streak_days": 5,
            }
        )

        self.assertFalse(form.is_valid())
        self.assertIn("streak_bonus", form.errors)

    def test_disabled_streak_clears_previous_settings(self):
        task = Task.objects.create(
            title="Exercise",
            reward=150,
            streak_days=5,
            streak_bonus=1000,
        )
        form = TaskForm(
            {"title": "Exercise", "reward": 150, "icon": "🏃"},
            instance=task,
        )

        self.assertTrue(form.is_valid(), form.errors)
        task = form.save()
        self.assertEqual(task.streak_days, 0)
        self.assertEqual(task.streak_bonus, 0)


class TaskStreakViewTests(TestCase):
    def setUp(self):
        self.parent = get_user_model().objects.create_user(
            "parent",
            password="Very-safe-pass-123!",
        )
        self.child = ChildProfile(name="Child", theme_selected=True)
        self.child.set_pin("1234")
        self.child.save()
        self.task = Task.objects.create(
            title="Exercise",
            reward=150,
            streak_days=3,
            streak_bonus=1000,
        )

    def test_parent_can_configure_streak_through_catalog_edit(self):
        client = Client()
        client.login(username="parent", password="Very-safe-pass-123!")

        response = client.post(
            reverse("parent_edit_catalog", args=["task", self.task.pk]),
            {
                "title": "Exercise",
                "reward": 150,
                "icon": "🏃",
                "streak_enabled": "on",
                "streak_days": 5,
                "streak_bonus": 1000,
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.task.refresh_from_db()
        self.assertEqual(self.task.streak_days, 5)
        self.assertEqual(self.task.streak_bonus, 1000)

    def test_child_dashboard_shows_streak_progress(self):
        today = timezone.localdate()
        record_task_streak_completion(
            child=self.child,
            task=self.task,
            completed_on=today - timedelta(days=2),
            required_days=3,
            bonus_points=1000,
        )
        record_task_streak_completion(
            child=self.child,
            task=self.task,
            completed_on=today - timedelta(days=1),
            required_days=3,
            bonus_points=1000,
        )
        client = Client()
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = "lt"

        response = client.post(
            reverse("child_select"),
            {"child_id": self.child.pk, "pin": "1234"},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "2 / 3 d. iki +1000 premijos")

    def test_parent_task_award_can_complete_a_streak(self):
        self.task.streak_days = 2
        self.task.save(update_fields=["streak_days"])
        client = Client()
        client.login(username="parent", password="Very-safe-pass-123!")
        first_day = timezone.localdate() - timedelta(days=1)

        for completed_on in (first_day, first_day + timedelta(days=1)):
            with patch(
                "economy.views.parent_actions.timezone.localdate",
                return_value=completed_on,
            ):
                response = client.post(
                    reverse("parent_award_task", args=[self.child.pk]),
                    {"task_ids": [self.task.pk]},
                    follow=True,
                )
            self.assertEqual(response.status_code, 200)

        self.child.refresh_from_db()
        self.assertEqual(self.child.balance, 1300)
        self.assertEqual(
            self.child.ledger_entries.filter(kind=LedgerKind.STREAK_BONUS).count(),
            1,
        )
