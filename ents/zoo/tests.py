import shutil
import tempfile
from datetime import date
from unittest import mock

from django.contrib.auth.models import Group, User
from django.test import TestCase, override_settings
from django.urls import reverse

from ents.models import Enrichment
from ents.tests import make_image_file

from .models import SpecialConcern, ASG, ASGApprovedItem, Animal, Behavior, BehaviorGoal, BehaviorScore, CalendarEntry, Division, Reinforcer, String, TrainingAnimal, TrainingSession

TEST_MEDIA_ROOT = tempfile.mkdtemp(prefix='zoo_test_media_')


def tearDownModule():
    shutil.rmtree(TEST_MEDIA_ROOT, ignore_errors=True)


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class ASGApprovedItemTests(TestCase):

    def test_food_and_non_food_items_are_split_by_assignment_flag(self):
        string = String.objects.create(name='Test String')
        asg = ASG.objects.create(name='Test ASG', string=string)
        food_item = Enrichment.objects.create(name='Grapes', photo=make_image_file(name='grapes.png'))
        toy_item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        ASGApprovedItem.objects.create(asg=asg, item=food_item, is_food=True)
        ASGApprovedItem.objects.create(asg=asg, item=toy_item)

        assignments = ASGApprovedItem.objects.filter(asg=asg).select_related('item')
        self.assertEqual(list(assignments.filter(is_food=True).values_list('item__name', flat=True)), ['Grapes'])
        self.assertEqual(list(assignments.filter(is_food=False).values_list('item__name', flat=True)), ['Ball'])


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class CalendarEntryTests(TestCase):

    def test_only_date_and_item_are_required(self):
        string = String.objects.create(name='Test String')
        asg = ASG.objects.create(name='Test ASG', string=string)
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        entry = CalendarEntry.objects.create(asg=asg, date='2026-09-02', item=item)
        entry.full_clean(exclude=['animal', 'behavior_goal'])  # only optional fields left blank
        self.assertIsNone(entry.behavior_goal)
        self.assertEqual(entry.gbs_score, '')


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class TrainingFlowTests(TestCase):

    def setUp(self):
        self.string = String.objects.create(name='Fossa String')
        self.animal = TrainingAnimal.objects.create(name='Mee-Noi', string=self.string)
        self.maintenance_behavior = Behavior.objects.create(name='Target', behavior_type='maintenance')
        self.new_behavior = Behavior.objects.create(name='Crate', behavior_type='new')
        self.animal.maintenance_behaviors.add(self.maintenance_behavior)
        self.animal.new_behaviors.add(self.new_behavior)
        self.reinforcer = Reinforcer.objects.create(name='Grapes')
        self.animal.reinforcers.add(self.reinforcer)

        self.keeper = User.objects.create_user('keeper', password='pw')
        self.keeper.strings.add(self.string)

    def test_training_entry_form_shows_only_this_animals_behaviors(self):
        self.client.force_login(self.keeper)
        response = self.client.get(reverse('zoo:training_entry', args=[self.animal.id]))
        self.assertContains(response, 'Target')
        self.assertContains(response, 'Crate')

    def test_maintenance_behaviors_pin_maintenance_behaviors_then_most_scored_first(self):
        pinned = Behavior.objects.create(name='Maintenance Behaviors', behavior_type='maintenance')
        busy = Behavior.objects.create(name='Station', behavior_type='maintenance')
        self.animal.maintenance_behaviors.add(pinned, busy)
        for day in (1, 2):
            session = TrainingSession.objects.create(animal=self.animal, date=date(2026, 9, day))
            BehaviorScore.objects.create(session=session, behavior=busy, score=3)
        # scores for another animal don't count
        other = TrainingAnimal.objects.create(name='Other', string=self.string)
        for day in (1, 2, 3):
            session = TrainingSession.objects.create(animal=other, date=date(2026, 9, day))
            BehaviorScore.objects.create(session=session, behavior=self.maintenance_behavior, score=3)

        self.client.force_login(self.keeper)
        form = self.client.get(reverse('zoo:training_entry', args=[self.animal.id])).context['form']
        self.assertEqual([f.label for f in form.maintenance_bound_fields()], ['Maintenance Behaviors', 'Station', 'Target'])

    def test_training_history_lists_sessions_and_is_open_to_any_keeper(self):
        self.client.post(reverse('zoo:training_entry', args=[self.animal.id]), {'date': '2026-09-15'})  # not logged in: ignored
        self.client.force_login(self.keeper)
        self.client.post(reverse('zoo:training_entry', args=[self.animal.id]), {
            'date': '2026-09-15', 'time_of_day': 'AM', 'reinforcer_1': self.reinforcer.id, 'comments': 'Good session',
            f'behavior_{self.maintenance_behavior.id}': '4',
        })
        page = self.client.get(reverse('zoo:training_history', args=[self.animal.id]))
        self.assertContains(page, 'Good session')
        self.assertContains(page, 'Target: 4')
        self.assertContains(page, 'Grapes')
        self.assertContains(self.client.get(reverse('zoo:training_entry', args=[self.animal.id])), 'History')

        # a keeper with no string assignments still gets to see it: keepers can access any training log
        other = User.objects.create_user('other', password='pw')
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse('zoo:training_history', args=[self.animal.id])).status_code, 200)

    def test_training_history_offers_table_and_graph_with_chart_data(self):
        session = TrainingSession.objects.create(animal=self.animal, date='2026-09-01')
        BehaviorScore.objects.create(session=session, behavior=self.maintenance_behavior, score=3)
        session2 = TrainingSession.objects.create(animal=self.animal, date='2026-09-08')
        BehaviorScore.objects.create(session=session2, behavior=self.maintenance_behavior, score=5)

        self.client.force_login(self.keeper)
        page = self.client.get(reverse('zoo:training_history', args=[self.animal.id]))
        self.assertContains(page, '>Table<')
        self.assertContains(page, '>Graph<')
        self.assertContains(page, '>Print<')
        self.assertContains(page, '"name": "Target"')
        self.assertContains(page, '"labels": ["2026-09-01 AM", "2026-09-08 AM"]')
        self.assertContains(page, '"data": [3, 5]')

    def test_training_history_comments_get_their_own_print_row(self):
        with_comment = TrainingSession.objects.create(animal=self.animal, date='2026-09-01', comments='Walked away twice')
        TrainingSession.objects.create(animal=self.animal, date='2026-09-08')  # no comment: no extra row

        self.client.force_login(self.keeper)
        page = self.client.get(reverse('zoo:training_history', args=[self.animal.id]))
        self.assertContains(page, '<tr class="print-only comment-row"><td colspan="8"><em>Comment:</em> Walked away twice</td></tr>')
        self.assertContains(page, '<tr class="print-only comment-row">', count=1)  # only the commented session gets a row
        self.assertContains(page, '<tr class="has-comment-row">', count=1)  # its own row drops the border shared with the comment

    def test_training_history_graph_is_one_chart_per_behavior_most_scored_first(self):
        session = TrainingSession.objects.create(animal=self.animal, date='2026-09-01')
        BehaviorScore.objects.create(session=session, behavior=self.maintenance_behavior, score=4)
        rare_behavior = Behavior.objects.create(name='Rare', behavior_type='maintenance')
        BehaviorScore.objects.create(session=session, behavior=rare_behavior, score=2)
        session2 = TrainingSession.objects.create(animal=self.animal, date='2026-09-08')
        BehaviorScore.objects.create(session=session2, behavior=self.maintenance_behavior, score=5)

        self.client.force_login(self.keeper)
        page = self.client.get(reverse('zoo:training_history', args=[self.animal.id]))
        names = [b['name'] for b in page.context['chart_data']['behaviors']]
        self.assertEqual(names, ['Target', 'Rare'])  # Target has 2 scores, Rare has 1
        self.assertContains(page, '<h6>Target</h6>')
        self.assertContains(page, '<h6>Rare</h6>')

    def test_training_form_warns_before_leaving_with_unsaved_changes(self):
        self.client.force_login(self.keeper)
        page = self.client.get(reverse('zoo:training_entry', args=[self.animal.id]))
        self.assertContains(page, 'beforeunload')

    def test_submitting_training_session_creates_behavior_scores(self):
        self.client.force_login(self.keeper)
        response = self.client.post(reverse('zoo:training_entry', args=[self.animal.id]), {
            'date': '2026-09-15',
            'time_of_day': 'PM',
            'reinforcer_1': self.reinforcer.id,
            f'behavior_{self.maintenance_behavior.id}': '4',
            f'behavior_{self.new_behavior.id}': '3',
        })
        self.assertEqual(response.status_code, 302)
        session = self.animal.training_sessions.get()
        self.assertEqual(session.trainer, self.keeper)
        self.assertEqual(session.time_of_day, 'PM')
        self.assertEqual(session.reinforcer_1, self.reinforcer)
        self.assertIsNone(session.reinforcer_2)
        scores = {score.behavior_id: score.score for score in session.behavior_scores.all()}
        self.assertEqual(scores[self.maintenance_behavior.id], 4)
        self.assertEqual(scores[self.new_behavior.id], 3)

        self.keeper.profile.refresh_from_db()
        self.assertEqual(self.keeper.profile.last_training_string, self.string)

    def test_training_entry_defaults_to_am_and_requires_am_or_pm(self):
        self.client.force_login(self.keeper)
        url = reverse('zoo:training_entry', args=[self.animal.id])
        page = self.client.get(url)
        self.assertContains(page, 'value="AM" id="id_time_of_day_0" required checked')  # AM is preselected
        self.assertContains(page, 'value="PM" id="id_time_of_day_1" required>')

        response = self.client.post(url, {'date': '2026-09-15'})
        self.assertEqual(response.status_code, 200)  # form shown again with an error
        self.assertFalse(self.animal.training_sessions.exists())

    def test_training_history_shows_am_pm_with_pm_first_on_the_same_day(self):
        am = TrainingSession.objects.create(animal=self.animal, date='2026-09-01', time_of_day='AM')
        pm = TrainingSession.objects.create(animal=self.animal, date='2026-09-01', time_of_day='PM')
        am_later = TrainingSession.objects.create(animal=self.animal, date='2026-09-01', time_of_day='AM')
        BehaviorScore.objects.create(session=pm, behavior=self.maintenance_behavior, score=5)
        BehaviorScore.objects.create(session=am, behavior=self.maintenance_behavior, score=2)

        self.client.force_login(self.keeper)
        page = self.client.get(reverse('zoo:training_history', args=[self.animal.id]))
        self.assertEqual(list(page.context['page_obj']), [pm, am_later, am])
        self.assertContains(page, 'Sept. 1, 2026 PM')
        behavior = page.context['chart_data']['behaviors'][0]
        self.assertEqual(behavior['labels'], ['2026-09-01 AM', '2026-09-01 PM'])
        self.assertEqual(behavior['data'], [2, 5])

    def test_submit_and_next_animal_goes_to_the_next_animal_in_the_string(self):
        next_animal = TrainingAnimal.objects.create(name='Zar', string=self.string)  # sorts after "Mee-Noi"
        self.client.force_login(self.keeper)
        url = reverse('zoo:training_entry', args=[self.animal.id])
        self.assertContains(self.client.get(url), 'Submit &amp; next animal (Zar)')

        response = self.client.post(url, {
            'date': '2026-09-15', 'time_of_day': 'AM', 'reinforcer_1': self.reinforcer.id,
            f'behavior_{self.maintenance_behavior.id}': '4', 'go_to_next': '1',
        })
        self.assertRedirects(response, reverse('zoo:training_entry', args=[next_animal.id]))
        self.assertTrue(self.animal.training_sessions.exists())

    def test_submit_and_next_animal_on_the_last_animal_goes_to_training_start(self):
        self.client.force_login(self.keeper)
        url = reverse('zoo:training_entry', args=[self.animal.id])
        self.assertNotContains(self.client.get(url), 'next animal')

        response = self.client.post(url, {
            'date': '2026-09-15', 'time_of_day': 'AM', 'reinforcer_1': self.reinforcer.id,
            f'behavior_{self.maintenance_behavior.id}': '4', 'go_to_next': '1',
        }, follow=True)
        self.assertRedirects(response, reverse('zoo:training_start'))
        self.assertContains(response, 'was the last training animal in')


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class KeeperAccessScopingTests(TestCase):

    def setUp(self):
        patcher = mock.patch('zoo.views._today', return_value=date(2026, 9, 19))  # calendar tests use Sept 2026
        patcher.start()
        self.addCleanup(patcher.stop)
        self.division = Division.objects.create(name='Aquatic')
        self.string = String.objects.create(name='Aquarium Bird/ Reptile', division=self.division)
        self.asg = ASG.objects.create(name='Penguin', string=self.string)
        self.animal = TrainingAnimal.objects.create(name='Penguin-African, Carl', string=self.string)

        self.assigned_keeper = User.objects.create_user('sarahh', password='1957')
        self.assigned_keeper.strings.add(self.string)

        self.unassigned_keeper = User.objects.create_user('audrey', password='1957')

        supervisor_group, _ = Group.objects.get_or_create(name='Supervisor')
        self.matching_supervisor = User.objects.create_user('boss2', password='pw', is_staff=True)
        self.matching_supervisor.groups.add(supervisor_group)
        self.matching_supervisor.profile.divisions.add(self.division)

        self.superuser = User.objects.create_superuser('root2', 'root2@example.com', 'pw')

    def test_unassigned_keeper_can_open_calendar(self):
        # regular keepers get every calendar, not just the strings they're assigned to
        self.client.force_login(self.unassigned_keeper)
        response = self.client.get(reverse('zoo:calendar_tab', args=[self.asg.id]))
        self.assertEqual(response.status_code, 200)

    def test_unassigned_keeper_can_open_reporting_and_training_but_not_list_management(self):
        self.client.force_login(self.unassigned_keeper)
        self.assertEqual(self.client.get(reverse('zoo:list_management_tab', args=[self.asg.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('zoo:reporting_view', args=[self.asg.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse('zoo:training_entry', args=[self.animal.id])).status_code, 200)

    def test_assigned_keeper_can_open_calendar(self):
        self.client.force_login(self.assigned_keeper)
        response = self.client.get(reverse('zoo:calendar_tab', args=[self.asg.id]))
        self.assertEqual(response.status_code, 200)

    def test_asg_list_shows_every_string_to_any_keeper(self):
        self.client.force_login(self.unassigned_keeper)
        response = self.client.get(reverse('zoo:asg_list'))
        self.assertContains(response, 'Penguin')

        self.client.force_login(self.assigned_keeper)
        response = self.client.get(reverse('zoo:asg_list'))
        self.assertContains(response, 'Penguin')

    def test_supervisor_in_matching_division_can_open_calendar(self):
        self.client.force_login(self.matching_supervisor)
        response = self.client.get(reverse('zoo:calendar_tab', args=[self.asg.id]))
        self.assertEqual(response.status_code, 200)

    def test_superuser_can_open_calendar(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse('zoo:calendar_tab', args=[self.asg.id]))
        self.assertEqual(response.status_code, 200)

    def test_animal_column_only_shows_when_the_calendar_has_animal_choices(self):
        self.client.force_login(self.assigned_keeper)
        page_url = reverse('zoo:calendar_tab', args=[self.asg.id])
        print_url = reverse('zoo:calendar_print', args=[self.asg.id, 2026, 9])
        for url in (page_url, print_url):
            self.assertNotContains(self.client.get(url), '>Animal<')
        response = self.client.get(page_url)
        self.assertNotContains(response, 'form-0-animal')

        Animal.objects.create(asg=self.asg, name='Carl')
        for url in (page_url, print_url):
            self.assertContains(self.client.get(url), '>Animal<')
        self.assertContains(self.client.get(page_url), 'form-0-animal')

    def test_past_months_are_read_only_but_can_still_be_copied(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item)
        CalendarEntry.objects.create(asg=self.asg, date='2026-08-03', item=item, do_score=3, notes='old note')
        self.client.force_login(self.assigned_keeper)
        aug = reverse('zoo:calendar_tab', args=[self.asg.id, 2026, 8])

        page = self.client.get(aug)
        self.assertContains(page, 'past month and is read only')
        self.assertNotContains(page, 'Changes not saved automatically')  # nothing to save in a past month
        self.assertContains(page, 'old note')
        for editable in ('form-0-date', '>Save changes<', '>+ Add row<', '>Paste<'):
            self.assertNotContains(page, editable)
        self.assertContains(page, '>Copy<')

        data = {
            'form-TOTAL_FORMS': '1', 'form-INITIAL_FORMS': '0', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
            'form-0-date': '2026-08-05', 'form-0-item': str(item.id),
        }
        self.assertContains(self.client.post(aug, data, follow=True), 'read only')
        self.assertEqual(CalendarEntry.objects.count(), 1)  # nothing added

        self.client.post(reverse('zoo:calendar_copy', args=[self.asg.id, 2026, 8]))  # copying from the past is the point
        self.assertContains(self.client.post(reverse('zoo:calendar_paste', args=[self.asg.id, 2026, 7]), follow=True), 'read only')
        self.client.post(reverse('zoo:calendar_paste', args=[self.asg.id, 2026, 10]))
        self.assertTrue(CalendarEntry.objects.filter(date='2026-10-03').exists())  # future months take pastes

        this_month = self.client.get(reverse('zoo:calendar_tab', args=[self.asg.id, 2026, 9]))
        self.assertContains(this_month, '>Save changes<')
        self.assertContains(this_month, 'Changes not saved automatically. Click Save changes at the bottom to save.')

    def test_calendar_animal_dropdown_offers_the_calendars_choices_only(self):
        Animal.objects.create(asg=self.asg, name='Carl/ Pat')
        other = ASG.objects.create(name='Other', string=self.string)
        Animal.objects.create(asg=other, name='Someone Else')
        self.client.force_login(self.assigned_keeper)
        response = self.client.get(reverse('zoo:calendar_tab', args=[self.asg.id]))
        self.assertContains(response, 'Carl/ Pat')
        self.assertNotContains(response, 'Someone Else')

    def test_calendar_item_dropdown_shows_name_and_comments(self):
        item = Enrichment.objects.create(name='Ball- 24”', photo=make_image_file(name='b24.png'))
        plain = Enrichment.objects.create(name='Feathers', photo=make_image_file(name='f.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item, comments='Stays up at tiger')
        ASGApprovedItem.objects.create(asg=self.asg, item=item, is_food=True, comments='Frozen')
        ASGApprovedItem.objects.create(asg=self.asg, item=plain)
        self.client.force_login(self.assigned_keeper)
        response = self.client.get(reverse('zoo:calendar_tab', args=[self.asg.id]))
        self.assertContains(response, 'Ball- 24” **Stays up at tiger | Frozen')
        self.assertContains(response, '>Feathers</option>')

    def test_item_comment_comes_before_calendar_comment(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='b.png'), comments='Rinse first')
        ASGApprovedItem.objects.create(asg=self.asg, item=item, comments='Stays up at tiger')
        self.client.force_login(self.assigned_keeper)
        response = self.client.get(reverse('zoo:calendar_tab', args=[self.asg.id]))
        self.assertContains(response, 'Ball **Rinse first | Stays up at tiger')

    def test_calendar_row_with_note_but_no_date_shows_message(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item)
        self.client.force_login(self.assigned_keeper)
        data = {
            'form-TOTAL_FORMS': '1', 'form-INITIAL_FORMS': '0', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
            'form-0-date': '', 'form-0-item': str(item.id), 'form-0-notes': 'chewed it',
        }
        response = self.client.post(reverse('zoo:calendar_tab', args=[self.asg.id]), data)
        self.assertContains(response, 'Please enter a date.')
        self.assertFalse(CalendarEntry.objects.exists())

        data['form-0-item'] = ''
        data['form-0-date'] = '2026-09-02'
        response = self.client.post(reverse('zoo:calendar_tab', args=[self.asg.id]), data)
        self.assertContains(response, 'Please choose an enrichment item.')

    def test_calendar_saves_initials_and_shows_the_column_between_date_and_animal(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item)
        self.client.force_login(self.assigned_keeper)
        url = reverse('zoo:calendar_tab', args=[self.asg.id])

        page = self.client.get(url)
        self.assertLess(page.content.decode().index('>Init<'), page.content.decode().index('>Enrichment item<'))

        data = {
            'form-TOTAL_FORMS': '1', 'form-INITIAL_FORMS': '0', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
            'form-0-date': '2026-09-02', 'form-0-item': str(item.id), 'form-0-initials': 'jd',
        }
        self.client.post(url, data)
        self.assertEqual(CalendarEntry.objects.get().initials, 'JD')  # always stored upper case

    def test_combine_checkboxes_are_present_for_every_row_keyed_by_form_index(self):
        # which checkboxes to actually show (2+ rows sharing a date/animal) is done live in
        # JS as the keeper edits, not server-side, so here we just confirm every row gets one,
        # hidden by default, keyed by its form index rather than the (possibly not-yet-saved) entry
        ball = Enrichment.objects.create(name='Ball', photo=make_image_file(name='b.png'))
        CalendarEntry.objects.create(asg=self.asg, date='2026-09-02', item=ball)

        self.client.force_login(self.assigned_keeper)
        page = self.client.get(reverse('zoo:calendar_tab', args=[self.asg.id])).content.decode()
        self.assertIn('>+<', page)
        self.assertIn('name="combine" value="0" style="display:none"', page)
        self.assertIn('Combine checked items', page)

    def test_combine_checked_items_creates_a_combined_item_and_removes_the_others(self):
        ball = Enrichment.objects.create(name='Ball', photo=make_image_file(name='b.png'))
        firehose = Enrichment.objects.create(name='Firehose', photo=make_image_file(name='f.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=ball)
        ASGApprovedItem.objects.create(asg=self.asg, item=firehose)
        first = CalendarEntry.objects.create(asg=self.asg, date='2026-09-03', item=ball, notes='chewed it', initials='JD')
        second = CalendarEntry.objects.create(asg=self.asg, date='2026-09-03', item=firehose)
        self.client.force_login(self.assigned_keeper)
        url = reverse('zoo:calendar_tab', args=[self.asg.id])

        data = {
            'form-TOTAL_FORMS': '5', 'form-INITIAL_FORMS': '2', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
            'form-0-id': str(first.id), 'form-0-date': '2026-09-03', 'form-0-initials': 'JD', 'form-0-item': str(ball.id),
            'form-0-notes': 'chewed it',
            'form-1-id': str(second.id), 'form-1-date': '2026-09-03', 'form-1-item': str(firehose.id),
            'action': 'combine', 'combine': ['0', '1'],
        }
        response = self.client.post(url, data, follow=True)
        self.assertContains(response, 'Combined 2 items into &quot;Ball + Firehose&quot;.')

        self.assertEqual(CalendarEntry.objects.count(), 1)
        merged = CalendarEntry.objects.get()
        self.assertEqual(merged.id, first.id)  # the earlier entry is kept and repointed
        self.assertEqual(merged.notes, 'chewed it')
        self.assertEqual(merged.initials, 'JD')
        self.assertEqual(merged.item.name, 'Ball + Firehose')
        self.assertEqual(set(merged.item.components.all()), {ball, firehose})
        self.assertTrue(ASGApprovedItem.objects.filter(asg=self.asg, item=merged.item).exists())

    def test_delete_row_removes_the_entry_on_save(self):
        ball = Enrichment.objects.create(name='Ball')
        ASGApprovedItem.objects.create(asg=self.asg, item=ball)
        keep = CalendarEntry.objects.create(asg=self.asg, date='2026-09-03', item=ball)
        gone = CalendarEntry.objects.create(asg=self.asg, date='2026-09-04', item=ball)
        self.client.force_login(self.assigned_keeper)
        self.client.post(reverse('zoo:calendar_tab', args=[self.asg.id]), {
            'form-TOTAL_FORMS': '3', 'form-INITIAL_FORMS': '2', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
            'form-0-id': str(keep.id), 'form-0-date': '2026-09-03', 'form-0-item': str(ball.id),
            'form-1-id': str(gone.id), 'form-1-date': '2026-09-04', 'form-1-item': str(ball.id), 'form-1-DELETE': 'on',
            # a half-filled new row that was deleted again: not saved, and no "choose an item" error
            'form-2-date': '2026-09-05', 'form-2-DELETE': 'on',
        })
        self.assertEqual(list(CalendarEntry.objects.all()), [keep])

    def test_combined_item_shows_its_components_current_comments(self):
        ball = Enrichment.objects.create(name='Ball', comments='Rinse first')
        firehose = Enrichment.objects.create(name='Firehose', comments='Check seams')
        ASGApprovedItem.objects.create(asg=self.asg, item=ball, comments='Float it')
        ASGApprovedItem.objects.create(asg=self.asg, item=firehose)
        first = CalendarEntry.objects.create(asg=self.asg, date='2026-09-03', item=ball)
        second = CalendarEntry.objects.create(asg=self.asg, date='2026-09-03', item=firehose)
        self.client.force_login(self.assigned_keeper)
        self.client.post(reverse('zoo:calendar_tab', args=[self.asg.id]), {
            'form-TOTAL_FORMS': '2', 'form-INITIAL_FORMS': '2', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
            'form-0-id': str(first.id), 'form-0-date': '2026-09-03', 'form-0-item': str(ball.id),
            'form-1-id': str(second.id), 'form-1-date': '2026-09-03', 'form-1-item': str(firehose.id),
            'action': 'combine', 'combine': ['0', '1'],
        })
        combo = Enrichment.objects.get(name='Ball + Firehose')
        assignment = ASGApprovedItem.objects.get(asg=self.asg, item=combo)
        self.assertEqual(combo.comments, '')  # nothing is copied
        self.assertEqual(assignment.full_comments(), 'Rinse first | Check seams | Float it')

        # later changes to a component show up on the combined item
        ball.comments = 'Rinse twice'
        ball.save()
        self.assertEqual(assignment.full_comments(), 'Rinse twice | Check seams | Float it')

    def test_combine_refuses_an_item_that_is_already_combined(self):
        ball = Enrichment.objects.create(name='Ball')
        combo = Enrichment.objects.create(name='Ball + Firehose')
        combo.components.add(ball)
        first = CalendarEntry.objects.create(asg=self.asg, date='2026-09-03', item=ball)
        second = CalendarEntry.objects.create(asg=self.asg, date='2026-09-03', item=combo)
        ASGApprovedItem.objects.create(asg=self.asg, item=ball)
        ASGApprovedItem.objects.create(asg=self.asg, item=combo)
        self.client.force_login(self.assigned_keeper)
        response = self.client.post(reverse('zoo:calendar_tab', args=[self.asg.id]), {
            'form-TOTAL_FORMS': '2', 'form-INITIAL_FORMS': '2', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
            'form-0-id': str(first.id), 'form-0-date': '2026-09-03', 'form-0-item': str(ball.id),
            'form-1-id': str(second.id), 'form-1-date': '2026-09-03', 'form-1-item': str(combo.id),
            'action': 'combine', 'combine': ['0', '1'],
        }, follow=True)
        self.assertContains(response, 'Not combined. Ball + Firehose is a combined item')
        self.assertEqual(CalendarEntry.objects.count(), 2)

    def test_combine_refuses_entries_for_different_dates_or_animals(self):
        ball = Enrichment.objects.create(name='Ball', photo=make_image_file(name='b.png'))
        firehose = Enrichment.objects.create(name='Firehose', photo=make_image_file(name='f.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=ball)
        ASGApprovedItem.objects.create(asg=self.asg, item=firehose)
        e1 = CalendarEntry.objects.create(asg=self.asg, date='2026-09-02', item=ball)
        e2 = CalendarEntry.objects.create(asg=self.asg, date='2026-09-03', item=firehose)
        self.client.force_login(self.assigned_keeper)
        url = reverse('zoo:calendar_tab', args=[self.asg.id])

        data = {
            'form-TOTAL_FORMS': '5', 'form-INITIAL_FORMS': '2', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
            'form-0-id': str(e1.id), 'form-0-date': '2026-09-02', 'form-0-item': str(ball.id),
            'form-1-id': str(e2.id), 'form-1-date': '2026-09-03', 'form-1-item': str(firehose.id),
            'action': 'combine', 'combine': ['0', '1'],
        }
        response = self.client.post(url, data, follow=True)
        self.assertContains(response, 'Checked items must be for the same animal and the same day.')
        self.assertEqual(CalendarEntry.objects.count(), 2)

    def test_blank_rows_fill_up_to_five_with_at_least_one(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item)
        self.client.force_login(self.assigned_keeper)
        url = reverse('zoo:calendar_tab', args=[self.asg.id, 2026, 9])

        def rows():
            response = self.client.get(url)
            formset = response.context['formset']
            return len(formset.initial_forms), len(formset.extra_forms)

        self.assertEqual(rows(), (0, 5))
        for day in range(1, 4):
            CalendarEntry.objects.create(asg=self.asg, date=f'2026-09-0{day}', item=item)
        self.assertEqual(rows(), (3, 2))      # 3 filled + 2 blank = 5
        for day in range(4, 8):
            CalendarEntry.objects.create(asg=self.asg, date=f'2026-09-0{day}', item=item)
        self.assertEqual(rows(), (7, 1))      # never fewer than 1 blank row

    def test_history_shows_just_the_score_codes(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        CalendarEntry.objects.create(asg=self.asg, date='2026-09-02', item=item, do_score=0, io_score=3, gbs_score='G')
        self.client.force_login(self.assigned_keeper)
        page = self.client.get(reverse('zoo:reporting_view', args=[self.asg.id]))
        self.assertContains(page, '<td>0</td>')   # a zero score still shows
        self.assertContains(page, '<td>3</td>')
        self.assertContains(page, '<td>G</td>')
        for explanation in ('High Response', 'No Response', 'Goal behavior achieved'):
            self.assertNotContains(page, explanation)

    def test_history_hides_entries_dated_after_today(self):
        past = Enrichment.objects.create(name='Past ball', photo=make_image_file(name='p.png'))
        today = Enrichment.objects.create(name='Today ball', photo=make_image_file(name='t.png'))
        future = Enrichment.objects.create(name='Future ball', photo=make_image_file(name='f.png'))
        CalendarEntry.objects.create(asg=self.asg, date='2026-09-18', item=past)
        CalendarEntry.objects.create(asg=self.asg, date='2026-09-19', item=today)  # "today" is pinned to 2026-09-19
        CalendarEntry.objects.create(asg=self.asg, date='2026-09-20', item=future)
        self.client.force_login(self.assigned_keeper)
        page = self.client.get(reverse('zoo:reporting_view', args=[self.asg.id]))
        self.assertContains(page, 'Past ball')
        self.assertContains(page, 'Today ball')
        self.assertNotContains(page, 'Future ball')

    def test_calendar_page_has_the_photo_overlay(self):
        self.client.force_login(self.assigned_keeper)
        page = self.client.get(reverse('zoo:calendar_tab', args=[self.asg.id]))
        self.assertContains(page, 'id="photo-overlay"')
        self.assertContains(page, 'item-thumb')

    def test_calendar_page_warns_before_leaving_with_unsaved_changes(self):
        self.client.force_login(self.assigned_keeper)
        page = self.client.get(reverse('zoo:calendar_tab', args=[self.asg.id]))
        self.assertContains(page, 'beforeunload')

    def test_calendar_page_is_not_cached_by_the_browser(self):
        self.client.force_login(self.assigned_keeper)
        response = self.client.get(reverse('zoo:calendar_tab', args=[self.asg.id]))
        self.assertIn('no-store', response['Cache-Control'])

    def test_print_view_has_entries_but_not_score_or_note_columns(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item, comments='Stays up')
        CalendarEntry.objects.create(asg=self.asg, date='2026-09-03', item=item, do_score=3, notes='secret keeper note')
        url = reverse('zoo:calendar_print', args=[self.asg.id, 2026, 9])

        self.client.force_login(self.assigned_keeper)
        response = self.client.get(url)
        self.assertContains(response, 'Ball **Stays up')
        self.assertContains(response, 'Enrichment item')
        for hidden in ('>DO<', '>IO<', '>GBS<', '>Notes<', 'secret keeper note'):
            self.assertNotContains(response, hidden)

        self.client.force_login(self.unassigned_keeper)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_save_and_print_goes_to_the_print_page_only_when_saved(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item)
        self.client.force_login(self.assigned_keeper)
        url = reverse('zoo:calendar_tab', args=[self.asg.id, 2026, 9])
        data = {
            'form-TOTAL_FORMS': '1', 'form-INITIAL_FORMS': '0', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
            'form-0-date': '2026-09-05', 'form-0-item': str(item.id), 'print_after': '1',
        }
        response = self.client.post(url, data)
        self.assertRedirects(response, reverse('zoo:calendar_print', args=[self.asg.id, 2026, 9]))
        self.assertEqual(CalendarEntry.objects.count(), 1)

        data['form-0-date'] = ''  # invalid row: stays on the calendar with the message, nothing extra saved
        self.assertContains(self.client.post(url, data), 'Please enter a date.')

    def test_save_and_next_calendar_goes_to_the_next_calendar_in_the_string(self):
        next_calendar = ASG.objects.create(name='Turtle', string=self.string)  # sorts after "Penguin"
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item)
        self.client.force_login(self.assigned_keeper)
        url = reverse('zoo:calendar_tab', args=[self.asg.id, 2026, 9])
        self.assertContains(self.client.get(url), 'Save &amp; next calendar (Turtle)')

        data = {
            'form-TOTAL_FORMS': '1', 'form-INITIAL_FORMS': '0', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
            'form-0-date': '2026-09-05', 'form-0-item': str(item.id), 'go_to_next': '1',
        }
        response = self.client.post(url, data)
        self.assertRedirects(response, reverse('zoo:calendar_tab', args=[next_calendar.id, 2026, 9]))
        self.assertEqual(CalendarEntry.objects.count(), 1)

    def test_save_and_next_calendar_on_the_last_calendar_goes_to_the_calendar_list(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item)
        self.client.force_login(self.assigned_keeper)
        url = reverse('zoo:calendar_tab', args=[self.asg.id, 2026, 9])
        self.assertNotContains(self.client.get(url), 'next calendar')

        data = {
            'form-TOTAL_FORMS': '1', 'form-INITIAL_FORMS': '0', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
            'form-0-date': '2026-09-05', 'form-0-item': str(item.id), 'go_to_next': '1',
        }
        response = self.client.post(url, data, follow=True)
        self.assertRedirects(response, reverse('zoo:asg_list'))
        self.assertContains(response, 'was the last calendar in')

    def test_saving_a_date_outside_the_month_shows_an_error(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item)
        self.client.force_login(self.assigned_keeper)
        data = {
            'form-TOTAL_FORMS': '2', 'form-INITIAL_FORMS': '0', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
            'form-0-date': '2026-09-05', 'form-0-item': str(item.id),
            'form-1-date': '2026-10-05', 'form-1-item': str(item.id),
        }
        response = self.client.post(reverse('zoo:calendar_tab', args=[self.asg.id, 2026, 9]), data)
        self.assertContains(response, 'Date must be in September 2026.')
        self.assertNotContains(response, 'Please enter a date.')
        self.assertFalse(CalendarEntry.objects.exists())  # nothing saved until the row is fixed

    def test_copy_and_paste_month_drops_days_that_do_not_exist(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        gone = Enrichment.objects.create(name='Rope', photo=make_image_file(name='rope.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item)
        ASGApprovedItem.objects.create(asg=self.asg, item=gone)
        choice = Animal.objects.create(asg=self.asg, name='Carl')
        goal = BehaviorGoal.objects.create(name='Roll')
        self.asg.behavior_goals.add(goal)
        CalendarEntry.objects.create(asg=self.asg, date='2026-08-03', item=item, animal=choice, behavior_goal=goal, do_score=3, notes='x')
        CalendarEntry.objects.create(asg=self.asg, date='2026-08-31', item=item)
        CalendarEntry.objects.create(asg=self.asg, date='2026-08-10', item=gone)
        ASGApprovedItem.objects.filter(asg=self.asg, item=gone).delete()

        self.client.force_login(self.assigned_keeper)
        self.client.post(reverse('zoo:calendar_copy', args=[self.asg.id, 2026, 8]))  # no form data: copies saved entries
        response = self.client.post(reverse('zoo:calendar_paste', args=[self.asg.id, 2026, 9]), follow=True)

        september = CalendarEntry.objects.filter(date__year=2026, date__month=9)
        self.assertEqual(september.count(), 1)
        entry = september.get()
        self.assertEqual((entry.date.day, entry.animal, entry.behavior_goal), (3, choice, goal))
        self.assertIsNone(entry.do_score)  # scores and notes are not copied
        self.assertEqual(entry.notes, '')
        self.assertContains(response, 'has no day 31')
        self.assertContains(response, 'no longer approved')

        response = self.client.post(reverse('zoo:calendar_paste', args=[self.asg.id, 2026, 9]), follow=True)
        self.assertEqual(september.count(), 1)  # pasting twice doesn't duplicate
        self.assertContains(response, 'already in this month')

    def test_copy_uses_unsaved_rows_on_the_page(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item)
        self.client.force_login(self.assigned_keeper)
        url = reverse('zoo:calendar_copy', args=[self.asg.id, 2026, 8])
        data = {
            'form-TOTAL_FORMS': '2', 'form-INITIAL_FORMS': '0', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
            'form-0-date': '2026-08-05', 'form-0-item': str(item.id),
            'form-1-date': '', 'form-1-item': '',
        }
        reply = self.client.post(url, data).json()
        self.assertEqual(reply['level'], 'success')
        self.assertEqual(self.client.session['calendar_clipboard']['entries'][0]['day'], 5)
        self.assertFalse(CalendarEntry.objects.exists())  # copying saves nothing

        data['form-1-notes'] = 'no date or item'
        reply = self.client.post(url, data).json()
        self.assertEqual(reply['level'], 'warning')
        self.assertIn('Please enter a date.', reply['message'])

    def test_paste_without_copy_or_from_another_calendar_is_refused(self):
        self.client.force_login(self.assigned_keeper)
        response = self.client.post(reverse('zoo:calendar_paste', args=[self.asg.id, 2026, 9]), follow=True)
        self.assertContains(response, 'Nothing to paste yet')

        other = ASG.objects.create(name='Other', string=self.string)
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        CalendarEntry.objects.create(asg=other, date='2026-08-03', item=item)
        self.client.post(reverse('zoo:calendar_copy', args=[other.id, 2026, 8]))
        response = self.client.post(reverse('zoo:calendar_paste', args=[self.asg.id, 2026, 9]), follow=True)
        self.assertContains(response, 'only works within the same calendar')
        self.assertFalse(CalendarEntry.objects.filter(asg=self.asg).exists())

    def test_supervisor_can_add_and_remove_concerns_and_goals(self):
        supervisor_group, _ = Group.objects.get_or_create(name='Supervisor')
        supervisor = User.objects.create_user('boss3', password='pw', is_staff=True)
        supervisor.groups.add(supervisor_group)
        supervisor.profile.divisions.add(self.division)
        url = reverse('zoo:list_management_tab', args=[self.asg.id])

        self.client.force_login(supervisor)
        self.client.post(url, {'add_concern': '  No   steel in tires '})
        self.client.post(url, {'add_concern': 'no steel in tires'})  # same text: reuses the concern
        self.client.post(url, {'add_goal_text': 'Roll'})
        self.assertEqual(SpecialConcern.objects.count(), 1)
        concern = self.asg.special_concerns.get()
        goal = self.asg.behavior_goals.get()
        self.assertEqual((concern.text, goal.name), ('No steel in tires', 'Roll'))

        self.client.post(url, {'remove_concern': concern.id})
        self.client.post(url, {'remove_goal': goal.id})
        self.assertFalse(self.asg.special_concerns.exists() or self.asg.behavior_goals.exists())
        self.assertTrue(SpecialConcern.objects.filter(pk=concern.id).exists())  # only unlinked from this calendar

        self.client.force_login(self.assigned_keeper)
        self.assertEqual(self.client.post(url, {'add_concern': 'Sneaky'}).status_code, 403)
        self.assertEqual(self.client.post(url, {'remove_concern': concern.id}).status_code, 403)
        self.assertFalse(SpecialConcern.objects.filter(text='Sneaky').exists())

    def test_supervisor_can_add_and_remove_approved_items(self):
        supervisor_group, _ = Group.objects.get_or_create(name='Supervisor')
        supervisor = User.objects.create_user('boss4', password='pw', is_staff=True)
        supervisor.groups.add(supervisor_group)
        supervisor.profile.divisions.add(self.division)
        item = Enrichment.objects.create(name='Coloring', photo=make_image_file(name='c.png'))
        url = reverse('zoo:list_management_tab', args=[self.asg.id])

        self.client.force_login(supervisor)
        self.client.post(url, {'add_item': 'nonfood', 'item': item.id, 'comments': 'Non-toxic only', 'rate': '2'})
        self.client.post(url, {'add_item': 'food', 'item': item.id})  # same item, other column
        self.client.post(url, {'add_item': 'food', 'item': item.id})  # duplicate: ignored
        rows = ASGApprovedItem.objects.filter(asg=self.asg)
        self.assertEqual(rows.count(), 2)
        nonfood = rows.get(is_food=False)
        self.assertEqual((nonfood.comments, nonfood.rate), ('Non-toxic only', '2'))
        response = self.client.get(url)
        self.assertContains(response, 'Approved non-food enrichment')
        self.assertContains(response, 'Approved food enrichment')
        self.assertContains(response, '1 item<')  # one item in each column

        self.client.post(url, {'remove_item': nonfood.id})
        self.assertEqual(rows.count(), 1)

        self.client.force_login(self.assigned_keeper)
        self.assertEqual(self.client.post(url, {'add_item': 'food', 'item': item.id, 'comments': 'x'}).status_code, 403)
        self.assertEqual(self.client.post(url, {'remove_item': rows.get().id}).status_code, 403)
        self.assertEqual(rows.count(), 1)

    def test_supervisor_can_edit_an_approved_items_comments(self):
        supervisor_group, _ = Group.objects.get_or_create(name='Supervisor')
        supervisor = User.objects.create_user('boss5', password='pw', is_staff=True)
        supervisor.groups.add(supervisor_group)
        supervisor.profile.divisions.add(self.division)
        item = Enrichment.objects.create(name='Coloring', photo=make_image_file(name='c.png'))
        assignment = ASGApprovedItem.objects.create(asg=self.asg, item=item)
        url = reverse('zoo:list_management_tab', args=[self.asg.id])

        self.client.force_login(supervisor)
        response = self.client.post(url, {'edit_comments': assignment.id, 'comments': '  Stays up at tiger  '}, follow=True)
        assignment.refresh_from_db()
        self.assertEqual(assignment.comments, 'Stays up at tiger')
        self.assertContains(response, 'Updated comments for Coloring.')
        self.assertContains(response, 'Stays up at tiger')

        # blanking it out clears the comment
        self.client.post(url, {'edit_comments': assignment.id, 'comments': ''})
        assignment.refresh_from_db()
        self.assertEqual(assignment.comments, '')

        self.client.force_login(self.assigned_keeper)
        self.assertEqual(self.client.post(url, {'edit_comments': assignment.id, 'comments': 'Sneaky'}).status_code, 403)
        assignment.refresh_from_db()
        self.assertEqual(assignment.comments, '')

    def test_list_management_is_for_supervisors_only(self):
        url = reverse('zoo:list_management_tab', args=[self.asg.id])
        for page in (reverse('zoo:calendar_tab', args=[self.asg.id]), reverse('zoo:asg_list')):
            self.client.force_login(self.assigned_keeper)
            self.assertNotContains(self.client.get(page), 'List management')
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {'name': 'Sneaky'}).status_code, 403)

        self.client.force_login(self.matching_supervisor)
        self.assertContains(self.client.get(reverse('zoo:calendar_tab', args=[self.asg.id])), 'List management')
        self.assertContains(self.client.get(reverse('zoo:asg_list')), 'List management')
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_list_management_photos_open_in_an_overlay(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item, comments='Stays up')
        self.client.force_login(self.matching_supervisor)
        page = self.client.get(reverse('zoo:list_management_tab', args=[self.asg.id]))
        self.assertContains(page, 'id="photo-overlay"')
        self.assertContains(page, 'class="row-photo"')
        self.assertContains(page, 'data-caption="Ball **Stays up"')

    def test_list_management_print_page_for_supervisors_only(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item, comments='Stays up')
        food = Enrichment.objects.create(name='Grapes', photo=make_image_file(name='g.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=food, is_food=True)
        url = reverse('zoo:list_management_print', args=[self.asg.id])

        self.client.force_login(self.assigned_keeper)
        self.assertEqual(self.client.get(url).status_code, 403)

        self.client.force_login(self.matching_supervisor)
        self.assertContains(self.client.get(reverse('zoo:list_management_tab', args=[self.asg.id])), url)  # Print link
        page = self.client.get(url)
        self.assertContains(page, 'Approved non-food enrichment (1)')
        self.assertContains(page, 'Approved food enrichment (1)')
        self.assertContains(page, 'Stays up')

    def test_supervisor_can_add_and_remove_animal_choice(self):
        self.client.force_login(self.matching_supervisor)
        url = reverse('zoo:list_management_tab', args=[self.asg.id])
        self.client.post(url, {'name': 'Rocky/ Raza'})
        choice = self.asg.animals.get()
        self.assertEqual(choice.name, 'Rocky/ Raza')
        self.client.post(url, {'remove_animal': choice.id})
        self.assertFalse(self.asg.animals.exists())

    def test_training_animals_list_is_open_to_any_keeper(self):
        url = reverse('zoo:training_ajax_animals_for_string')
        self.client.force_login(self.assigned_keeper)
        self.assertContains(self.client.get(url, {'string_id': self.string.id}), 'Penguin-African, Carl')
        self.client.force_login(self.unassigned_keeper)
        self.assertContains(self.client.get(url, {'string_id': self.string.id}), 'Penguin-African, Carl')


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class SupervisorPermissionTests(TestCase):

    def setUp(self):
        self.division = Division.objects.create(name='Terrestrial')
        self.keeper = User.objects.create_user('keeper2', password='pw')
        self.supervisor = User.objects.create_user('boss', password='pw')
        supervisor_group, _ = Group.objects.get_or_create(name='Supervisor')
        self.supervisor.groups.add(supervisor_group)
        self.supervisor.profile.divisions.add(self.division)

    def test_keeper_cannot_reach_manage_items(self):
        self.client.force_login(self.keeper)
        response = self.client.get(reverse('createView'))
        self.assertEqual(response.status_code, 403)

    def test_supervisor_can_reach_manage_items(self):
        self.client.force_login(self.supervisor)
        response = self.client.get(reverse('createView'))
        self.assertEqual(response.status_code, 200)

    def test_supervisor_bulk_assign_creates_asg_approved_items(self):
        string = String.objects.create(name='Test String', division=self.division)
        asg1 = ASG.objects.create(name='ASG One', string=string)
        asg2 = ASG.objects.create(name='ASG Two', string=string)
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))

        self.client.force_login(self.supervisor)
        response = self.client.post(reverse('createView'), {
            'action': 'add_to_lists',
            'items': [item.id],
            'asgs': [asg1.id, asg2.id],
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ASGApprovedItem.objects.filter(item=item).count(), 2)

    def test_lookup_lists_calendar_lists_and_supervisor_can_remove_one_or_all(self):
        string = String.objects.create(name='Test String', division=self.division)
        asg1 = ASG.objects.create(name='List One', string=string)
        asg2 = ASG.objects.create(name='List Two', string=string)
        other_string = String.objects.create(name='Other Division', division=Division.objects.create(name='Aquatic'))
        asg3 = ASG.objects.create(name='List Three', string=other_string)
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        for asg in (asg1, asg2, asg3):
            ASGApprovedItem.objects.create(asg=asg, item=item)
        ASGApprovedItem.objects.create(asg=asg1, item=item, is_food=True)  # same item in both columns

        self.client.force_login(self.supervisor)
        lookup = self.client.get(reverse('zoo:item_ajax_asgs_for_item'), {'item_id': item.id}).json()
        self.assertEqual(sorted(a['name'] for a in lookup['asgs']), ['List One', 'List Two'])  # own division only, no repeats

        url = reverse('zoo:item_remove_from_asgs')
        self.client.post(url, {'item_id': item.id, 'asg_id': asg2.id})
        self.assertEqual(sorted(ASGApprovedItem.objects.filter(item=item).values_list('asg__name', flat=True)), ['List One', 'List One', 'List Three'])
        self.client.post(url, {'item_id': item.id})   # all lists in the supervisor's division
        self.assertEqual(list(ASGApprovedItem.objects.filter(item=item).values_list('asg__name', flat=True)), ['List Three'])

        self.client.force_login(self.keeper)
        self.assertEqual(self.client.post(url, {'item_id': item.id}).status_code, 403)

    def test_manage_items_page_holds_the_calendar_list_functions(self):
        self.client.force_login(self.supervisor)
        page = self.client.get(reverse('createView'))
        self.assertContains(page, "Look up an item's calendar lists")
        self.assertContains(page, 'Remove from all calendar lists')
        self.assertContains(page, 'Add item(s) to calendar list(s)')
        self.assertContains(page, 'id="search-3"')
        self.assertNotContains(page, 'Item Assignments')  # the separate page is gone

    def test_item_assignments_page_and_menu_link_are_gone(self):
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.get('/zoo/supervisor/items/').status_code, 404)
        self.assertNotContains(self.client.get(reverse('zoo:asg_list')), 'Item Assignments')

    def test_supervisor_cannot_assign_items_to_other_divisions_asg(self):
        other_division = Division.objects.create(name='Aquatic')
        other_string = String.objects.create(name='Other String', division=other_division)
        other_asg = ASG.objects.create(name='Other ASG', string=other_string)
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))

        self.client.force_login(self.supervisor)
        response = self.client.post(reverse('createView'), {
            'action': 'add_to_lists',
            'items': [item.id],
            'asgs': [other_asg.id],
        })
        self.assertEqual(response.status_code, 200)  # form re-rendered with a validation error
        self.assertEqual(ASGApprovedItem.objects.filter(item=item).count(), 0)


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class DivisionScopingTests(TestCase):

    def setUp(self):
        self.division_a = Division.objects.create(name='Terrestrial')
        self.division_b = Division.objects.create(name='Aquatic')
        self.string_a = String.objects.create(name='String A', division=self.division_a)
        self.string_b = String.objects.create(name='String B', division=self.division_b)
        self.asg_a = ASG.objects.create(name='ASG A', string=self.string_a)
        self.asg_b = ASG.objects.create(name='ASG B', string=self.string_b)

        supervisor_group, _ = Group.objects.get_or_create(name='Supervisor')
        self.supervisor_a = User.objects.create_user('supA', password='pw', is_staff=True)
        self.supervisor_a.groups.add(supervisor_group)
        self.supervisor_a.profile.divisions.add(self.division_a)

        self.superuser = User.objects.create_superuser('root', 'root@example.com', 'pw')

    def test_supervisor_changelist_only_shows_own_division(self):
        self.client.force_login(self.supervisor_a)
        response = self.client.get('/admin/zoo/asg/')
        self.assertContains(response, 'ASG A')
        self.assertNotContains(response, 'ASG B')

    def test_supervisor_cannot_open_other_divisions_object(self):
        self.client.force_login(self.supervisor_a)
        response = self.client.get(f'/admin/zoo/asg/{self.asg_b.id}/change/')
        self.assertEqual(response.status_code, 302)  # "does not exist" redirect, not the change form
        response = self.client.get(f'/admin/zoo/asg/{self.asg_a.id}/change/')
        self.assertEqual(response.status_code, 200)

    def test_supervisor_add_form_only_offers_own_division_strings(self):
        self.client.force_login(self.supervisor_a)
        response = self.client.get('/admin/zoo/asg/add/')
        self.assertContains(response, 'String A')
        self.assertNotContains(response, 'String B')

    def test_superuser_sees_both_divisions(self):
        self.client.force_login(self.superuser)
        response = self.client.get('/admin/zoo/asg/')
        self.assertContains(response, 'ASG A')
        self.assertContains(response, 'ASG B')


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class ManageTrainingTests(TestCase):

    def setUp(self):
        self.division_a = Division.objects.create(name='Terrestrial')
        self.division_b = Division.objects.create(name='Aquatic')
        self.string_a = String.objects.create(name='String A', division=self.division_a)
        self.string_b = String.objects.create(name='String B', division=self.division_b)
        self.animal = TrainingAnimal.objects.create(name='Rocky', string=self.string_a)
        self.animal_b = TrainingAnimal.objects.create(name='Carl', string=self.string_b)

        group, _ = Group.objects.get_or_create(name='Supervisor')
        self.supervisor = User.objects.create_user('supa', password='pw', is_staff=True)
        self.supervisor.groups.add(group)
        self.supervisor.profile.divisions.add(self.division_a)
        self.superuser = User.objects.create_superuser('rootm', 'r@example.com', 'pw')
        self.keeper = User.objects.create_user('kate', password='pw')
        self.url = reverse('zoo:manage_training')

    def post(self, do, **data):
        return self.client.post(self.url, {'do': do, **data}, follow=True)

    def test_link_and_page_are_for_supervisors_only(self):
        start = reverse('zoo:training_start')
        self.client.force_login(self.keeper)
        self.assertNotContains(self.client.get(start), 'Manage training logs')
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.supervisor)
        self.assertContains(self.client.get(start), 'Manage training logs')
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_master_list_print_link_and_page_for_supervisors_only(self):
        self.client.force_login(self.keeper)
        self.assertEqual(self.client.get(reverse('zoo:training_master_list_print')).status_code, 403)

        self.client.force_login(self.supervisor)
        self.assertContains(self.client.get(self.url), 'Print master list')

    def test_master_list_print_shows_strings_keepers_calendars_and_behaviors(self):
        keeper = User.objects.create_user('kaylee', password='pw')
        self.string_a.keepers.add(keeper)
        asg = ASG.objects.create(name='Tiger', string=self.string_a)
        maintenance = Behavior.objects.create(name='Target', behavior_type='maintenance')
        new = Behavior.objects.create(name='Crate', behavior_type='new')
        self.animal.maintenance_behaviors.add(maintenance)
        self.animal.new_behaviors.add(new)
        reinforcer = Reinforcer.objects.create(name='Grapes')
        self.animal.reinforcers.add(reinforcer)

        self.client.force_login(self.supervisor)
        page = self.client.get(reverse('zoo:training_master_list_print'))
        self.assertContains(page, 'String A')
        self.assertNotContains(page, 'String B')  # other division not shown
        self.assertContains(page, 'Kaylee')
        self.assertContains(page, 'Tiger')
        self.assertContains(page, 'Target')
        self.assertContains(page, 'Crate')
        self.assertContains(page, 'Grapes')

    def test_supervisor_only_sees_and_changes_own_division(self):
        self.client.force_login(self.supervisor)
        page = self.client.get(self.url)
        self.assertContains(page, 'String A')
        self.assertNotContains(page, 'String B')
        self.assertEqual(self.client.post(self.url, {'do': f'add_animal:{self.string_b.id}', f'new_animal_{self.string_b.id}': 'X'}).status_code, 404)
        self.assertEqual(self.client.post(self.url, {'do': f'delete_animal:{self.animal_b.id}'}).status_code, 404)
        self.assertTrue(TrainingAnimal.objects.filter(pk=self.animal_b.pk).exists())

    def test_supervisor_without_division_is_told_why_the_page_is_empty(self):
        loner = User.objects.create_user('loner', password='pw', is_staff=True)
        loner.groups.add(Group.objects.get(name='Supervisor'))
        self.client.force_login(loner)
        self.assertContains(self.client.get(self.url), 'not assigned to a division')

    def test_strings_add_rename_delete(self):
        self.client.force_login(self.supervisor)
        self.post('add_string', new_string='New String')
        new = String.objects.get(name='New String')
        self.assertEqual(new.division, self.division_a)  # supervisor's only division
        self.post(f'rename_string:{new.id}', **{f'rename_{new.id}': 'Renamed'})
        new.refresh_from_db()
        self.assertEqual(new.name, 'Renamed')
        self.assertContains(self.post(f'rename_string:{new.id}', **{f'rename_{new.id}': 'string a'}), 'already exists')
        self.assertContains(self.post(f'delete_string:{self.string_a.id}'), 'still has training animals')
        self.post(f'delete_string:{new.id}')
        self.assertFalse(String.objects.filter(pk=new.id).exists())

    def test_only_superuser_can_set_division(self):
        self.client.force_login(self.supervisor)
        response = self.client.post(self.url, {'do': f'set_division:{self.string_a.id}', f'division_{self.string_a.id}': self.division_b.id})
        self.assertEqual(response.status_code, 403)
        self.client.force_login(self.superuser)
        self.post(f'set_division:{self.string_a.id}', **{f'division_{self.string_a.id}': self.division_b.id})
        self.string_a.refresh_from_db()
        self.assertEqual(self.string_a.division, self.division_b)

    def test_keepers_add_and_remove(self):
        self.client.force_login(self.supervisor)
        self.post(f'add_keeper:{self.string_a.id}', **{f'new_keeper_{self.string_a.id}': self.keeper.id})
        self.assertIn(self.keeper, self.string_a.keepers.all())
        self.post(f'remove_keeper:{self.string_a.id}:{self.keeper.id}')
        self.assertFalse(self.string_a.keepers.exists())

    def test_supervisor_can_reset_a_keepers_password(self):
        self.keeper.set_password('1957')
        self.keeper.save()
        self.string_a.keepers.add(self.keeper)
        self.client.force_login(self.supervisor)
        response = self.post(f'reset_password:{self.string_a.id}:{self.keeper.id}')
        self.keeper.refresh_from_db()
        self.assertFalse(self.keeper.check_password('1957'))
        message = [str(m) for m in response.context['messages']][0]
        temporary = message.split(': ')[1].split(' ')[0]
        self.assertEqual(len(temporary), 8)
        self.assertTrue(self.keeper.check_password(temporary))   # the password shown is the new one
        self.assertContains(response, 'reset password')
        self.string_a.keepers.add(self.supervisor)
        page = self.client.get(self.url)
        self.assertContains(page, f'reset_password:{self.string_a.id}:{self.keeper.id}')
        self.assertNotContains(page, f'reset_password:{self.string_a.id}:{self.supervisor.id}')  # no link for supervisors

    def test_password_reset_is_limited_to_keepers_in_the_supervisors_strings(self):
        other_keeper = User.objects.create_user('other', password='1957')
        self.string_b.keepers.add(other_keeper)               # a string in another division
        self.string_a.keepers.add(self.supervisor)            # a supervisor listed as a keeper
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.post(self.url, {'do': f'reset_password:{self.string_b.id}:{other_keeper.id}'}).status_code, 404)
        self.assertEqual(self.client.post(self.url, {'do': f'reset_password:{self.string_a.id}:{self.supervisor.id}'}).status_code, 403)
        self.assertEqual(self.client.post(self.url, {'do': f'reset_password:{self.string_a.id}:{self.keeper.id}'}).status_code, 404)  # not this string's keeper
        other_keeper.refresh_from_db()
        self.assertTrue(other_keeper.check_password('1957'))

    def test_animals_add_and_delete(self):
        self.client.force_login(self.supervisor)
        self.post(f'add_animal:{self.string_a.id}', **{f'new_animal_{self.string_a.id}': 'Nety'})
        nety = TrainingAnimal.objects.get(name='Nety')
        self.assertEqual(nety.string, self.string_a)
        self.assertContains(self.post(f'add_animal:{self.string_a.id}', **{f'new_animal_{self.string_a.id}': 'ROCKY'}), 'already exists')
        self.post(f'delete_animal:{nety.id}')
        self.assertFalse(TrainingAnimal.objects.filter(pk=nety.id).exists())

    def test_move_animal_to_another_string(self):
        self.client.force_login(self.supervisor)
        another = String.objects.create(name='String C', division=self.division_a)
        self.post(f'move_animal:{self.animal.id}', **{f'move_animal_to_{self.animal.id}': another.id})
        self.animal.refresh_from_db()
        self.assertEqual(self.animal.string, another)
        response = self.post(f'move_animal:{self.animal.id}', **{f'move_animal_to_{self.animal.id}': another.id})
        self.assertContains(response, 'already on')  # moving to its own string again is a no-op with a message

    def test_move_animal_destination_is_limited_to_the_supervisors_divisions(self):
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.post(self.url, {'do': f'move_animal:{self.animal.id}', f'move_animal_to_{self.animal.id}': self.string_b.id}).status_code, 404)
        self.animal.refresh_from_db()
        self.assertEqual(self.animal.string, self.string_a)

    def test_behaviors_reinforcers_and_move_to_maintenance(self):
        self.client.force_login(self.supervisor)
        aid = self.animal.id
        self.post(f'add_behavior:{aid}:new', **{f'new_behavior_{aid}_new': 'Crate'})
        self.post(f'add_behavior:{aid}:maintenance', **{f'new_behavior_{aid}_maintenance': 'Target'})
        self.post(f'add_reinforcer:{aid}', **{f'new_reinforcer_{aid}': 'Grapes'})
        crate = self.animal.new_behaviors.get()
        self.assertEqual(self.animal.reinforcers.get().name, 'Grapes')

        self.post(f'move_behavior:{aid}:{crate.id}')
        self.assertFalse(self.animal.new_behaviors.exists())
        self.assertEqual(sorted(self.animal.maintenance_behaviors.values_list('name', flat=True)), ['Crate', 'Target'])
        self.assertEqual(Behavior.objects.get(name='Crate', behavior_type='maintenance').behavior_type, 'maintenance')

        target = self.animal.maintenance_behaviors.get(name='Target')
        self.post(f'remove_behavior:{aid}:maintenance:{target.id}')
        self.post(f'remove_reinforcer:{aid}:{self.animal.reinforcers.get().id}')
        self.assertEqual(self.animal.maintenance_behaviors.count(), 1)
        self.assertFalse(self.animal.reinforcers.exists())


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class WorkingDivisionTests(TestCase):

    def setUp(self):
        self.terrestrial = Division.objects.create(name='Terrestrial')
        self.aquatic = Division.objects.create(name='Aquatic')
        self.string_t = String.objects.create(name='Tiger String', division=self.terrestrial)
        self.string_a = String.objects.create(name='Penguin String', division=self.aquatic)
        ASG.objects.create(name='Tiger', string=self.string_t)
        ASG.objects.create(name='Penguins', string=self.string_a)
        group, _ = Group.objects.get_or_create(name='Supervisor')
        self.both = User.objects.create_user('both', password='pw', is_staff=True)
        self.both.groups.add(group)
        self.both.profile.divisions.add(self.terrestrial, self.aquatic)
        self.one = User.objects.create_user('one', password='pw', is_staff=True)
        self.one.groups.add(group)
        self.one.profile.divisions.add(self.terrestrial)
        self.keeper = User.objects.create_user('kay', password='pw')
        self.root = User.objects.create_superuser('rootw', 'r@example.com', 'pw')

    def pick(self, *divisions, next_url=None):
        return self.client.post(reverse('zoo:set_divisions'), {
            'division': [d.id for d in divisions], 'next': next_url or reverse('zoo:asg_list'),
        }, follow=True)

    def test_checkboxes_only_for_people_with_more_than_one_division(self):
        # regular keepers can work in every division, so they get the checkboxes too whenever there's more than one
        for user, expected in ((self.both, True), (self.root, True), (self.one, False), (self.keeper, True)):
            self.client.force_login(user)
            self.assertEqual('Working in:' in self.client.get(reverse('zoo:asg_list')).content.decode(), expected, user.username)

    def test_keeper_sees_and_can_filter_every_division(self):
        self.client.force_login(self.keeper)
        page = self.client.get(reverse('zoo:asg_list'))
        self.assertContains(page, 'Tiger String')
        self.assertContains(page, 'Penguin String')  # everything ticked by default

        self.pick(self.terrestrial)
        page = self.client.get(reverse('zoo:asg_list'))
        self.assertContains(page, 'Tiger String')
        self.assertNotContains(page, 'Penguin String')

    def test_ticking_divisions_filters_calendars_and_manage_page(self):
        self.client.force_login(self.both)
        page = self.client.get(reverse('zoo:asg_list'))
        self.assertContains(page, 'Tiger String')
        self.assertContains(page, 'Penguin String')  # everything ticked by default

        self.pick(self.terrestrial)
        for url in (reverse('zoo:asg_list'), reverse('zoo:manage_training')):
            page = self.client.get(url)
            self.assertContains(page, 'Tiger String')
            self.assertNotContains(page, 'Penguin String')

        self.pick(self.aquatic, self.terrestrial)
        self.assertContains(self.client.get(reverse('zoo:asg_list')), 'Penguin String')

    def test_unticking_everything_is_refused(self):
        self.client.force_login(self.both)
        self.pick(self.aquatic)
        response = self.pick()
        self.assertContains(response, 'Keep at least one division ticked.')
        self.assertNotContains(self.client.get(reverse('zoo:asg_list')), 'Tiger String')  # still just Aquatic

    def test_superuser_filter_and_manage_items_scope(self):
        self.client.force_login(self.root)
        self.pick(self.aquatic)
        page = self.client.get(reverse('zoo:asg_list'))
        self.assertNotContains(page, 'Tiger String')
        manage_page = self.client.get(reverse('createView'))
        self.assertContains(manage_page, 'Penguins')
        self.assertNotContains(manage_page, '>Tiger<')

    def test_cannot_pick_a_division_you_do_not_have_or_redirect_off_site(self):
        self.client.force_login(self.one)
        response = self.client.post(reverse('zoo:set_divisions'), {'division': [self.aquatic.id], 'next': 'https://evil.example/'})
        self.assertRedirects(response, reverse('zoo:asg_list'))
        self.assertNotContains(self.client.get(reverse('zoo:asg_list')), 'Penguin String')


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class ManageCalendarsTests(TestCase):

    def setUp(self):
        self.division_a = Division.objects.create(name='Terrestrial')
        self.division_b = Division.objects.create(name='Aquatic')
        self.string_a = String.objects.create(name='String A', division=self.division_a)
        self.string_b = String.objects.create(name='String B', division=self.division_b)
        self.asg = ASG.objects.create(name='Tiger', string=self.string_a)

        group, _ = Group.objects.get_or_create(name='Supervisor')
        self.supervisor = User.objects.create_user('super_cal', password='pw', is_staff=True)
        self.supervisor.groups.add(group)
        self.supervisor.profile.divisions.add(self.division_a)
        self.superuser = User.objects.create_superuser('rootc', 'r@example.com', 'pw')
        self.keeper = User.objects.create_user('keeper_cal', password='pw')
        self.url = reverse('zoo:manage_calendars')

    def post(self, do, **data):
        return self.client.post(self.url, {'do': do, **data}, follow=True)

    def test_link_and_page_are_for_supervisors_only(self):
        list_url = reverse('zoo:asg_list')
        self.client.force_login(self.keeper)
        self.assertNotContains(self.client.get(list_url), 'Manage Calendars')
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.supervisor)
        self.assertContains(self.client.get(list_url), 'Manage Calendars')
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_supervisor_only_sees_and_changes_own_division(self):
        other_asg = ASG.objects.create(name='Penguin', string=self.string_b)
        self.client.force_login(self.supervisor)
        page = self.client.get(self.url)
        self.assertContains(page, 'String A')
        self.assertNotContains(page, 'String B')
        self.assertEqual(self.client.post(self.url, {'do': f'add_calendar:{self.string_b.id}', f'new_calendar_{self.string_b.id}': 'X'}).status_code, 404)
        self.assertEqual(self.client.post(self.url, {'do': f'delete_calendar:{other_asg.id}'}).status_code, 404)
        self.assertTrue(ASG.objects.filter(pk=other_asg.pk).exists())

    def test_add_rename_and_delete_calendar(self):
        self.client.force_login(self.supervisor)
        self.post(f'add_calendar:{self.string_a.id}', **{f'new_calendar_{self.string_a.id}': 'Maned Wolf'})
        wolf = ASG.objects.get(name='Maned Wolf')
        self.assertEqual(wolf.string, self.string_a)
        self.assertContains(self.post(f'add_calendar:{self.string_a.id}', **{f'new_calendar_{self.string_a.id}': 'tiger'}), 'already exists')

        self.post(f'rename_calendar:{wolf.id}', **{f'rename_calendar_{wolf.id}': 'Red Wolf'})
        wolf.refresh_from_db()
        self.assertEqual(wolf.name, 'Red Wolf')
        self.assertContains(self.post(f'rename_calendar:{wolf.id}', **{f'rename_calendar_{wolf.id}': 'tiger'}), 'already exists')

        self.post(f'delete_calendar:{wolf.id}')
        self.assertFalse(ASG.objects.filter(pk=wolf.pk).exists())

    def test_add_calendar_from_copies_concerns_notes_and_items(self):
        concern = SpecialConcern.objects.create(text='Watch closely')
        self.asg.special_concerns.add(concern)
        self.asg.notes = 'Do not feed after dark'
        self.asg.save()
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=item, is_food=False, comments='Watch it', rate='3')
        food = Enrichment.objects.create(name='Grapes', photo=make_image_file(name='g.png'))
        ASGApprovedItem.objects.create(asg=self.asg, item=food, is_food=True)
        goal = BehaviorGoal.objects.create(name='Roll')
        self.asg.behavior_goals.add(goal)

        self.client.force_login(self.supervisor)
        self.post(f'add_calendar_from:{self.string_a.id}', **{
            f'new_calendar_from_{self.string_a.id}': 'Tiger Two', f'copy_from_{self.string_a.id}': self.asg.id,
        })
        clone = ASG.objects.get(name='Tiger Two')
        self.assertEqual(clone.string, self.string_a)
        self.assertEqual(clone.notes, 'Do not feed after dark')
        self.assertEqual(list(clone.special_concerns.values_list('text', flat=True)), ['Watch closely'])
        self.assertEqual(list(clone.behavior_goals.values_list('name', flat=True)), ['Roll'])
        rows = {a.item.name: a for a in clone.item_assignments.all()}
        self.assertEqual((rows['Ball'].is_food, rows['Ball'].comments, rows['Ball'].rate), (False, 'Watch it', '3'))
        self.assertTrue(rows['Grapes'].is_food)
        # the original calendar is untouched, and animal choices are not copied
        self.assertEqual(self.asg.item_assignments.count(), 2)
        self.assertFalse(clone.animals.exists())

    def test_add_calendar_from_requires_a_name_and_a_source(self):
        self.client.force_login(self.supervisor)
        response = self.post(f'add_calendar_from:{self.string_a.id}', **{f'copy_from_{self.string_a.id}': self.asg.id})
        self.assertContains(response, 'Enter a name')
        self.assertFalse(ASG.objects.filter(string=self.string_a).exclude(pk=self.asg.pk).exists())

        empty_string = String.objects.create(name='Empty String', division=self.division_a)
        response = self.post(f'add_calendar_from:{empty_string.id}', **{f'new_calendar_from_{empty_string.id}': 'X'})
        self.assertContains(response, 'Choose a calendar to copy from')

    def test_move_calendar_to_another_string(self):
        self.client.force_login(self.supervisor)
        another = String.objects.create(name='String C', division=self.division_a)
        self.post(f'move_calendar:{self.asg.id}', **{f'move_to_{self.asg.id}': another.id})
        self.asg.refresh_from_db()
        self.assertEqual(self.asg.string, another)
        response = self.post(f'move_calendar:{self.asg.id}', **{f'move_to_{self.asg.id}': another.id})
        self.assertContains(response, 'already on')  # moving to its own string again is a no-op with a message

    def test_move_calendar_destination_is_limited_to_the_supervisors_divisions(self):
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.post(self.url, {'do': f'move_calendar:{self.asg.id}', f'move_to_{self.asg.id}': self.string_b.id}).status_code, 404)
        self.asg.refresh_from_db()
        self.assertEqual(self.asg.string, self.string_a)

    def test_delete_refused_when_calendar_has_saved_entries(self):
        item = Enrichment.objects.create(name='Ball', photo=make_image_file(name='ball.png'))
        CalendarEntry.objects.create(asg=self.asg, date='2026-09-02', item=item)
        self.client.force_login(self.supervisor)
        response = self.post(f'delete_calendar:{self.asg.id}')
        self.assertContains(response, 'saved calendar entries')
        self.assertTrue(ASG.objects.filter(pk=self.asg.pk).exists())

    def test_superuser_can_manage_any_division(self):
        other = ASG.objects.create(name='Penguin', string=self.string_b)
        self.client.force_login(self.superuser)
        page = self.client.get(self.url)
        self.assertContains(page, 'String A')
        self.assertContains(page, 'String B')
        self.post(f'delete_calendar:{other.id}')
        self.assertFalse(ASG.objects.filter(pk=other.pk).exists())
