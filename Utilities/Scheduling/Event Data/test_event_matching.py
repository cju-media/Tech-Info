import unittest

from event_matching import follow_renames, match_renames


def ev(name, time='7:30pm-9:30pm', date='2026-12-22'):
    return {'date': date, 'name': name, 'call_time': time}


class MatchRenames(unittest.TestCase):
    def test_real_renames_from_the_saved_history(self):
        for old, new in [('Christmas Eve Rehearsal', 'Christmas Eve 8pm Rehearsal'),
                         ('LA Choral Lab Recording', 'LA Choral Lab Recording (TBD)')]:
            self.assertEqual(match_renames({'a': ev(old)}, {'b': ev(new)}), {'a': 'b'})

    def test_complete_retitle_in_the_same_slot(self):
        self.assertEqual(match_renames({'a': ev('TBD')}, {'b': ev('Smith Wedding')}), {'a': 'b'})

    def test_title_and_time_edited_together(self):
        self.assertEqual(match_renames({'a': ev('Winter Sing')},
                                       {'b': ev('Winter Sing-Along', '8am-11am')}), {'a': 'b'})

    def test_removed_event_is_still_gone(self):
        self.assertEqual(match_renames({'a': ev('Gala'), 'k': ev('Service')},
                                       {'k': ev('Service')}), {})

    def test_unrelated_event_at_another_time_is_not_a_rename(self):
        self.assertEqual(match_renames({'a': ev('Smith Wedding', '1pm-4pm')},
                                       {'b': ev('Jazz Concert')}), {})

    def test_blank_times_do_not_make_a_match(self):
        self.assertEqual(match_renames({'a': ev('Gala', '')}, {'b': ev('Funeral', '')}), {})

    def test_other_date_is_not_a_rename(self):
        self.assertEqual(match_renames({'a': ev('Gala')}, {'b': ev('Gala', date='2026-12-23')}), {})

    def test_two_renames_in_one_slot_pair_by_title(self):
        self.assertEqual(
            match_renames({'a': ev('Choir Rehearsal'), 'b': ev('Youth Pageant')},
                          {'c': ev('Youth Pageant (TBD)'), 'd': ev('Choir Rehearsal 2')}),
            {'a': 'd', 'b': 'c'})

    def test_ambiguous_slot_is_not_guessed(self):
        self.assertEqual(match_renames({'a': ev('Gala'), 'b': ev('Wedding')},
                                       {'c': ev('Xylophone Jury')}), {})


class FollowRenames(unittest.TestCase):
    def test_state_moves_to_the_new_id(self):
        assignments, details, old_names = follow_renames(
            {'Danny': ['a', 'k'], 'Marc': []},
            {'a': ev('Christmas Eve Rehearsal'), 'k': ev('Service')},
            {'b': ev('Christmas Eve 8pm Rehearsal'), 'k': ev('Service')})
        self.assertEqual(assignments, {'Danny': ['b', 'k'], 'Marc': []})
        self.assertEqual(set(details), {'b', 'k'})
        self.assertEqual(old_names, {'b': 'Christmas Eve Rehearsal'})

    def test_id_change_without_a_title_change_is_not_reported(self):
        _, details, old_names = follow_renames({}, {'a': ev('Gala')}, {'b': ev('Gala')})
        self.assertEqual((set(details), old_names), ({'b'}, {}))


if __name__ == '__main__':
    unittest.main()
