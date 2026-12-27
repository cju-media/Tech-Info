"""Unit tests for generate_service_ad.py's pure helpers.

Run from this directory:  python -m unittest test_generate_service_ad -v

Covers which broadcast gets advertised and how it's presented, without
touching the YouTube API, Chrome or Drive.
"""

import datetime
import os
import sys
import unittest
from unittest import mock

from generate_service_ad import (
    CARD_FRAGMENT,
    build_qr_data_uri,
    mini_channel,
    subscribe_url,
    watch_url,
    GRACE,
    LEAD,
    TZ,
    best_thumbnail,
    build_html,
    format_when,
    service_labels,
    stream_is_current,
    parse_api_time,
    pick_next_broadcast,
    subscriber_text,
    day_services,
    multi_labels,
    service_name,
    services_strip,
)

NOW = datetime.datetime(2026, 9, 18, 9, 0, tzinfo=TZ)


def video(vid, start, *, ended=None, title='Sunday Worship', thumbs=None):
    details = {'scheduledStartTime': start}
    if ended:
        details['actualEndTime'] = ended
    return {
        'id': vid,
        'snippet': {'title': title,
                    'thumbnails': thumbs or {'maxres': {'url': f'https://x/{vid}.jpg'}}},
        'liveStreamingDetails': details,
    }


class ParseApiTime(unittest.TestCase):
    def test_utc_is_converted_to_church_time(self):
        # YouTube returns UTC; the card prints service times, so printing the
        # stamp as-is would advertise a 10:30am service as 5:30pm.
        dt = parse_api_time('2026-09-20T17:30:00Z')
        self.assertEqual(dt.strftime('%-I:%M %p'), '10:30 AM')
        self.assertEqual(dt.day, 20)

    def test_offset_form_is_handled(self):
        self.assertEqual(parse_api_time('2026-09-20T10:30:00-07:00').hour, 10)

    def test_junk_is_none(self):
        self.assertIsNone(parse_api_time('nope'))
        self.assertIsNone(parse_api_time(None))
        self.assertIsNone(parse_api_time(''))


class BestThumbnail(unittest.TestCase):
    def test_prefers_the_widescreen_sizes(self):
        # 'high' and below are 4:3 with the image letterboxed inside, which
        # looks like a mistake filling a 16:9 card.
        thumbs = {'high': {'url': 'h'}, 'maxres': {'url': 'm'},
                  'standard': {'url': 's'}}
        self.assertEqual(best_thumbnail(thumbs), 'm')
        del thumbs['maxres']
        self.assertEqual(best_thumbnail(thumbs), 's')

    def test_falls_back_rather_than_returning_nothing(self):
        # A broadcast whose custom thumbnail hasn't processed still gets one.
        self.assertEqual(best_thumbnail({'default': {'url': 'd'}}), 'd')

    def test_no_thumbnails_is_none(self):
        self.assertIsNone(best_thumbnail({}))
        self.assertIsNone(best_thumbnail(None))


class PickNextBroadcast(unittest.TestCase):
    def test_picks_the_soonest_upcoming(self):
        got = pick_next_broadcast([
            video('later', '2026-09-27T17:30:00Z'),
            video('sooner', '2026-09-20T17:30:00Z'),
        ], NOW)
        self.assertEqual(got['id'], 'sooner')

    def test_a_finished_broadcast_becomes_the_placeholder(self):
        """Between a service ending and the next being created there is
        nothing scheduled. The last one stays on the card rather than falling
        back to a generic channel card -- a real service with a real
        thumbnail says more, and the labels make clear it has happened."""
        got = pick_next_broadcast([
            video('done', '2026-09-20T17:30:00Z', ended='2026-09-20T19:00:00Z'),
        ], NOW)
        self.assertIsNotNone(got)
        self.assertEqual(got['id'], 'done')

    def test_an_upcoming_broadcast_beats_a_finished_one(self):
        got = pick_next_broadcast([
            video('done', '2026-09-13T17:30:00Z', ended='2026-09-13T19:00:00Z'),
            video('next', '2026-09-27T17:30:00Z'),
        ], NOW)
        self.assertEqual(got['id'], 'next')

    def test_the_most_recent_past_broadcast_wins(self):
        got = pick_next_broadcast([
            video('older', '2026-09-06T17:30:00Z', ended='2026-09-06T19:00:00Z'),
            video('newer', '2026-09-13T17:30:00Z', ended='2026-09-13T19:00:00Z'),
        ], NOW)
        self.assertEqual(got['id'], 'newer')

    def test_a_service_in_progress_still_shows(self):
        # Scheduled an hour ago, no end time: the screens should keep
        # advertising it rather than flipping to the channel card mid-worship.
        started = (NOW - datetime.timedelta(hours=1)).astimezone(datetime.timezone.utc)
        got = pick_next_broadcast([video('live', started.isoformat())], NOW)
        self.assertEqual(got['id'], 'live')

    def test_a_long_past_broadcast_is_kept_as_the_placeholder(self):
        stale = (NOW - GRACE - datetime.timedelta(hours=1)).astimezone(datetime.timezone.utc)
        got = pick_next_broadcast([video('old', stale.isoformat())], NOW)
        self.assertEqual(got['id'], 'old')

    def test_broadcasts_with_no_schedule_are_ignored(self):
        self.assertIsNone(pick_next_broadcast(
            [{'id': 'x', 'snippet': {}, 'liveStreamingDetails': {}}], NOW))

    def test_empty_playlist_is_none(self):
        self.assertIsNone(pick_next_broadcast([], NOW))
        self.assertIsNone(pick_next_broadcast(None, NOW))

    def test_carries_the_thumbnail_through(self):
        got = pick_next_broadcast([video('v', '2026-09-20T17:30:00Z')], NOW)
        self.assertEqual(got['thumbnail'], 'https://x/v.jpg')


class FormatWhen(unittest.TestCase):
    def test_today_and_tomorrow_read_naturally(self):
        self.assertTrue(format_when(NOW + datetime.timedelta(hours=2), NOW)
                        .startswith('Today at'))
        self.assertTrue(format_when(NOW + datetime.timedelta(days=1), NOW)
                        .startswith('Tomorrow at'))

    def test_further_out_names_the_day(self):
        sunday = datetime.datetime(2026, 9, 20, 10, 30, tzinfo=TZ)
        self.assertEqual(format_when(sunday, NOW), 'Sunday, September 20 at 10:30 AM')

    def test_missing_start_is_blank(self):
        self.assertEqual(format_when(None, NOW), '')


class SubscriberText(unittest.TestCase):
    def test_rounds_the_way_youtube_shows_it(self):
        self.assertEqual(subscriber_text('3410'), '3.4K subscribers')
        self.assertEqual(subscriber_text('1200000'), '1.2M subscribers')
        self.assertEqual(subscriber_text('2000'), '2K subscribers')

    def test_small_counts_and_singular(self):
        self.assertEqual(subscriber_text('980'), '980 subscribers')
        self.assertEqual(subscriber_text('1'), '1 subscriber')

    def test_junk_is_blank(self):
        self.assertEqual(subscriber_text(None), '')
        self.assertEqual(subscriber_text('lots'), '')


class Markup(unittest.TestCase):
    def test_stream_card_shows_the_thumbnail_and_time(self):
        svc = {'title': 'Sunday Worship', 'thumb_uri': 'data:image/jpeg;base64,AAA',
               'start': datetime.datetime(2026, 9, 20, 10, 30, tzinfo=TZ)}
        out = build_html(svc, None, NOW)
        self.assertIn('data:image/jpeg;base64,AAA', out)
        self.assertIn('Upcoming Service', out)
        self.assertIn('Sunday, September 20 at 10:30 AM', out)
        self.assertNotIn('class="channel"', out)

    def test_no_broadcast_falls_back_to_the_channel_card(self):
        out = build_html(None, {'title': 'First Church', 'handle': '@x',
                                'subscribers': '3.4K subscribers',
                                'avatar_uri': 'data:image/png;base64,BBB'}, NOW)
        self.assertIn('Subscribe', out)
        self.assertIn('First Church', out)
        self.assertIn('Next service to be announced', out)

    def test_a_broadcast_whose_thumbnail_failed_uses_the_channel_card(self):
        # Better a channel card than a card with a hole where the ad goes.
        svc = {'title': 'Sunday Worship', 'thumb_uri': '',
               'start': datetime.datetime(2026, 9, 20, 10, 30, tzinfo=TZ)}
        self.assertIn('Subscribe', build_html(svc, {}, NOW))

    def test_hidden_subscriber_count_is_not_printed(self):
        out = build_html(None, {'title': 'First Church', 'hidden_subs': True,
                                'subscribers': '3.4K subscribers'}, NOW)
        self.assertNotIn('3.4K', out)

    def test_channel_card_survives_a_missing_avatar(self):
        self.assertIn('avatar-blank', build_html(None, {'title': 'First Church'}, NOW))


class CanonicalCardName(unittest.TestCase):
    """The card is found in Drive by a fragment of its filename, because
    renumber_rotation.py renames every copy into the folder's running order.
    That same fragment is what cleanup_events_folder.py refuses to trash, so
    the two have to agree or the card either goes stale or gets deleted."""

    def setUp(self):
        base = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
        for extra in (os.path.join(base, os.pardir, 'Worship Scripts', 'worship workflows'),
                      os.path.join(base, 'Rotation')):
            extra = os.path.abspath(extra)
            if extra not in sys.path:
                sys.path.insert(0, extra)

    def test_cleanup_never_trashes_this_card(self):
        from cleanup_events_folder import is_protected_flyer
        for name in (f'{CARD_FRAGMENT}.png', f'07 - {CARD_FRAGMENT}.PNG'):
            with self.subTest(name=name):
                self.assertTrue(is_protected_flyer(name),
                                f'cleanup_events_folder.py would auto-trash {name}')

    def test_rotation_recognises_this_card(self):
        # If the rotation job didn't see it as an info card it would be
        # numbered as an event flyer and break the alternation.
        from drive_cards import card_fragment
        self.assertEqual(card_fragment(f'09 - {CARD_FRAGMENT}.png'), CARD_FRAGMENT)

    def test_fragment_is_in_the_shared_card_table(self):
        from drive_cards import CARDS, ROTATION
        self.assertIn(CARD_FRAGMENT, CARDS)
        self.assertIn(CARD_FRAGMENT, ROTATION)

class SubscribeQr(unittest.TestCase):
    """Both cards carry a QR to the channel's subscribe dialog."""

    CH = {'handle': '@1stchurchla', 'id': 'UCabc123'}

    def test_url_opens_the_subscribe_dialog(self):
        # Without sub_confirmation=1 a scan just lands on the channel page,
        # which is the difference between a scan that subscribes and one
        # that doesn't.
        self.assertEqual(subscribe_url(self.CH),
                         'https://www.youtube.com/@1stchurchla?sub_confirmation=1')

    def test_falls_back_to_the_channel_id_without_a_handle(self):
        self.assertEqual(subscribe_url({'handle': '', 'id': 'UCabc123'}),
                         'https://www.youtube.com/channel/UCabc123?sub_confirmation=1')

    def test_no_channel_means_no_url(self):
        self.assertEqual(subscribe_url({}), '')
        self.assertEqual(subscribe_url(None), '')

    def test_qr_is_an_inline_svg_data_uri(self):
        uri = build_qr_data_uri(subscribe_url(self.CH))
        self.assertTrue(uri.startswith('data:image/svg+xml'), uri[:40])

    def test_qr_uri_is_attribute_safe(self):
        self.assertNotIn('"', build_qr_data_uri(subscribe_url(self.CH)))

    def test_no_url_means_no_qr(self):
        self.assertEqual(build_qr_data_uri(''), '')

    def test_missing_segno_degrades_instead_of_crashing(self):
        with mock.patch.dict(sys.modules, {'segno': None}):
            self.assertEqual(build_qr_data_uri(subscribe_url(self.CH)), '')

    def test_stream_card_carries_the_qr(self):
        svc = {'title': 'Sunday Worship', 'thumb_uri': 'data:image/jpeg;base64,AAA',
               'start': datetime.datetime(2026, 9, 20, 10, 30, tzinfo=TZ)}
        out = build_html(svc, self.CH, NOW)
        self.assertIn('Scan to Subscribe', out)
        self.assertIn('QR code to subscribe on YouTube', out)

    def test_channel_card_carries_the_qr(self):
        out = build_html(None, dict(self.CH, title='First Church'), NOW)
        self.assertIn('Scan to Subscribe', out)

    def test_card_renders_without_a_channel(self):
        # An API hiccup fetching the channel must cost the QR, not the card.
        svc = {'title': 'Sunday Worship', 'thumb_uri': 'data:image/jpeg;base64,AAA',
               'start': datetime.datetime(2026, 9, 20, 10, 30, tzinfo=TZ)}
        out = build_html(svc, None, NOW)
        self.assertIn('data:image/jpeg;base64,AAA', out)
        self.assertNotIn('Scan to Subscribe', out)


class MiniChannelPreview(unittest.TestCase):
    """The stream card carries a compact channel identity above the QR: the
    thumbnail says what the service is, but nothing on it says whose channel
    the code subscribes you to."""

    CH = {'title': 'First Congregational Church of LA', 'handle': '@firstchurchla',
          'id': 'UCabc123', 'subscribers': '4.1K subscribers',
          'avatar_uri': 'data:image/png;base64,AAA'}

    SVC = {'title': 'Sunday Worship', 'thumb_uri': 'data:image/jpeg;base64,BBB',
           'start': datetime.datetime(2026, 9, 20, 10, 30, tzinfo=TZ)}

    def test_stream_card_shows_the_channel_above_the_qr(self):
        out = build_html(self.SVC, self.CH, NOW)
        self.assertIn('mini-avatar', out)
        self.assertIn('First Congregational Church of LA', out)
        self.assertIn('@firstchurchla', out)
        self.assertIn('4.1K subscribers', out)
        # Preview first, code second.
        self.assertLess(out.index('class="mini"'), out.index('class="qr"'))

    def test_channel_card_does_not_repeat_the_preview(self):
        # That card already *is* the channel preview, full size.
        out = build_html(None, self.CH, NOW)
        self.assertNotIn('class="mini"', out)

    def test_no_channel_name_means_no_preview(self):
        self.assertEqual(mini_channel({}), '')
        self.assertEqual(mini_channel(None), '')

    def test_preview_survives_a_missing_avatar(self):
        out = mini_channel({'title': 'First Church'})
        self.assertIn('avatar-blank', out)
        self.assertIn('First Church', out)

    def test_hidden_subscriber_count_is_not_shown_in_the_preview(self):
        out = mini_channel(dict(self.CH, hidden_subs=True))
        self.assertNotIn('4.1K', out)


class ServiceLabels(unittest.TestCase):
    """The card stays up for three hours past the scheduled start so the
    screens keep advertising a service that's actually happening. Before
    this, it went on saying "Sunday at 10:30 AM" the whole time -- an
    invitation to something the reader had already missed the start of."""

    START = datetime.datetime(2026, 9, 20, 10, 30, tzinfo=TZ)

    def test_before_the_service_it_sells_the_time(self):
        heading, when = service_labels(self.START,
                                       datetime.datetime(2026, 9, 18, 9, 0, tzinfo=TZ))
        self.assertEqual(heading, 'Upcoming Service')
        self.assertEqual(when, 'Sunday, September 20 at 10:30 AM')

    def test_on_the_morning_it_still_sells_the_time(self):
        heading, when = service_labels(self.START,
                                       datetime.datetime(2026, 9, 20, 9, 0, tzinfo=TZ))
        self.assertEqual(heading, 'Upcoming Service')
        self.assertEqual(when, 'Today at 10:30 AM')

    def test_once_under_way_it_points_at_the_stream(self):
        # Inside the three-hour grace window only: 13:31 is past it.
        for hour in (10, 11, 12):
            now = datetime.datetime(2026, 9, 20, hour, 31, tzinfo=TZ)
            with self.subTest(hour=hour):
                heading, when = service_labels(self.START, now)
                self.assertEqual(heading, "Today's Service")
                self.assertEqual(when, 'Watch on YouTube')

    def test_a_service_that_spilled_past_midnight_is_not_called_today(self):
        # A late-evening broadcast plus the grace window crosses the date
        # line, and "Today's Service" would be a lie the next morning.
        late = datetime.datetime(2026, 9, 20, 23, 0, tzinfo=TZ)
        heading, when = service_labels(late,
                                       datetime.datetime(2026, 9, 21, 1, 0, tzinfo=TZ))
        self.assertEqual(heading, 'Past Service')
        self.assertEqual(when, 'Watch on YouTube')

    def test_after_the_grace_window_it_becomes_the_past_service(self):
        """It stays up as the placeholder until the next stream is created,
        so it has to stop calling itself today's."""
        for now in (datetime.datetime(2026, 9, 20, 14, 0, tzinfo=TZ),
                    datetime.datetime(2026, 9, 23, 9, 0, tzinfo=TZ)):
            with self.subTest(now=now):
                heading, when = service_labels(self.START, now)
                self.assertEqual(heading, 'Past Service')
                self.assertEqual(when, 'Watch on YouTube')

    def test_no_start_falls_back_to_upcoming(self):
        self.assertEqual(service_labels(None, NOW), ('Upcoming Service', ''))

    def test_the_rendered_card_uses_them(self):
        svc = {'title': 'Sunday Worship', 'thumb_uri': 'data:image/jpeg;base64,AAA',
               'start': self.START}
        out = build_html(svc, None, datetime.datetime(2026, 9, 20, 11, 15, tzinfo=TZ))
        # The heading specifically: "Upcoming Service" also appears in the
        # page <title> and the thumbnail's alt text, neither of which is
        # rendered, so a bare assertNotIn would fail on invisible markup.
        self.assertIn("<h1>Today's Service</h1>", out)
        self.assertNotIn('<h1>Upcoming Service</h1>', out)
        self.assertIn('Watch on YouTube', out)
        self.assertNotIn('10:30 AM', out)


class QrTarget(unittest.TestCase):
    """Before a service the code subscribes; once it's under way the card
    says "Watch on YouTube", so the code goes to the broadcast -- sending
    someone to a subscribe dialog is not what that line offered them."""

    CH = {'handle': '@firstchurchla', 'id': 'UCabc123'}
    START = datetime.datetime(2026, 9, 20, 10, 30, tzinfo=TZ)

    def svc(self, vid='o87JyZNAKeM'):
        return {'id': vid, 'title': 'Sunday Worship', 'start': self.START,
                'thumb_uri': 'data:image/jpeg;base64,AAA'}

    def test_watch_url_is_the_broadcast(self):
        self.assertEqual(watch_url({'id': 'o87JyZNAKeM'}),
                         'https://www.youtube.com/watch?v=o87JyZNAKeM')

    def test_watch_url_without_an_id_is_blank(self):
        self.assertEqual(watch_url({}), '')
        self.assertEqual(watch_url(None), '')

    def test_before_the_service_the_code_subscribes(self):
        out = build_html(self.svc(), self.CH,
                         datetime.datetime(2026, 9, 18, 9, 0, tzinfo=TZ))
        self.assertIn('Scan to Subscribe', out)
        self.assertNotIn('Scan to Watch', out)

    def test_once_under_way_the_code_goes_to_the_broadcast(self):
        out = build_html(self.svc(), self.CH,
                         datetime.datetime(2026, 9, 20, 11, 15, tzinfo=TZ))
        self.assertIn('Scan to Watch', out)
        self.assertNotIn('Scan to Subscribe', out)
        self.assertIn('QR code linking to the service broadcast', out)

    def test_without_a_video_id_it_falls_back_to_subscribing(self):
        # A code that goes nowhere is worse than one that goes to the channel.
        out = build_html(self.svc(vid=''), self.CH,
                         datetime.datetime(2026, 9, 20, 11, 15, tzinfo=TZ))
        self.assertIn('Scan to Subscribe', out)

    def test_the_past_service_card_also_points_at_the_broadcast(self):
        # It says "Watch on YouTube" in that state too.
        out = build_html(self.svc(), self.CH,
                         datetime.datetime(2026, 9, 23, 9, 0, tzinfo=TZ))
        self.assertIn('Scan to Watch', out)
        self.assertIn('<h1>Past Service</h1>', out)

    def test_the_channel_card_always_subscribes(self):
        out = build_html(None, dict(self.CH, title='First Church'),
                         datetime.datetime(2026, 9, 20, 11, 15, tzinfo=TZ))
        self.assertIn('Scan to Subscribe', out)
        self.assertNotIn('Scan to Watch', out)


class LeadIn(unittest.TestCase):
    """The card only changes when it's regenerated, and the Sunday timer
    fires at 10:27 for a 10:30 service. With no lead-in that run still saw
    "not started yet" and rendered "Upcoming Service" with a subscribe code,
    so the wrong card stayed up until 10:42 -- twelve minutes in."""

    START = datetime.datetime(2026, 9, 27, 10, 30, tzinfo=TZ)

    def at(self, hour, minute):
        return datetime.datetime(2026, 9, 27, hour, minute, tzinfo=TZ)

    def test_the_1027_timer_produces_the_live_card(self):
        heading, when = service_labels(self.START, self.at(10, 27))
        self.assertEqual(heading, "Today's Service")
        self.assertEqual(when, 'Watch on YouTube')
        self.assertTrue(stream_is_current(self.START, self.at(10, 27)))

    def test_it_flips_exactly_one_lead_before_the_start(self):
        self.assertFalse(stream_is_current(self.START,
                                           self.START - LEAD - datetime.timedelta(minutes=1)))
        self.assertTrue(stream_is_current(self.START, self.START - LEAD))

    def test_an_hour_before_it_still_sells_the_time(self):
        heading, when = service_labels(self.START, self.at(9, 27))
        self.assertEqual(heading, 'Upcoming Service')
        self.assertEqual(when, 'Today at 10:30 AM')

    def test_the_lead_clears_the_sunday_timer(self):
        # The timer fires three minutes before the start; the lead-in has to
        # be longer than that or the run lands on the wrong side of it.
        self.assertGreater(LEAD, datetime.timedelta(minutes=3))

    def test_the_line_and_the_code_never_disagree(self):
        """The invariant worth protecting: whenever the card says "Watch on
        YouTube" the code must go to the broadcast, never to a subscribe
        dialog."""
        svc = {'id': 'vid', 'title': 'Sunday Worship', 'start': self.START,
               'thumb_uri': 'data:image/jpeg;base64,AAA'}
        ch = {'handle': '@firstchurchla', 'id': 'UCabc'}
        for hour in range(7, 23):
            for minute in (0, 14, 15, 27, 30, 42):
                now = self.at(hour, minute)
                with self.subTest(now=f'{hour:02d}:{minute:02d}'):
                    out = build_html(svc, ch, now)
                    says_watch = 'Watch on YouTube' in out
                    code_watches = 'Scan to Watch' in out
                    self.assertEqual(says_watch, code_watches)


class SeveralServicesInOneDay(unittest.TestCase):
    """Christmas Eve: 5:30, 8pm and 11pm, each with its own public broadcast."""

    EVE = datetime.date(2026, 12, 24)

    def at(self, hour, minute=0, day=None):
        return datetime.datetime.combine(day or self.EVE, datetime.time(hour, minute), tzinfo=TZ)

    def stamp(self, hour, minute=0, day=None):
        return self.at(hour, minute, day).astimezone(datetime.timezone.utc).isoformat().replace('+00:00', 'Z')

    def playlist(self, ended_530=False, private_800=False):
        kids = video('k530', self.stamp(17, 30), title='Christmas Eve || A Children\'s Christmas Eve',
                     ended=self.stamp(18, 40) if ended_530 else None)
        candles = video('c800', self.stamp(20), title='Christmas Eve || Candlelight Service')
        if private_800:
            candles['status'] = {'privacyStatus': 'private'}
        late = video('m1100', self.stamp(23), title='Christmas Eve || Midnight Mass')
        sunday = video('sun', self.stamp(10, 30, datetime.date(2026, 12, 27)), title='ChristmasTide 1 || Light')
        return [sunday, late, kids, candles]

    def test_the_whole_evening_is_listed_days_ahead(self):
        s = pick_next_broadcast(self.playlist(), self.at(15, day=datetime.date(2026, 12, 20)))
        self.assertEqual([x['id'] for x in day_services(s)], ['k530', 'c800', 'm1100'])
        self.assertEqual(multi_labels(s, self.at(15, day=datetime.date(2026, 12, 20))),
                         ('Upcoming Services', 'Thursday, December 24'))

    def test_a_finished_service_drops_off_and_the_next_leads(self):
        now = self.at(18, 50)
        s = pick_next_broadcast(self.playlist(ended_530=True), now)
        self.assertEqual([x['id'] for x in day_services(s)], ['c800', 'm1100'])
        self.assertEqual(multi_labels(s, now), ('Upcoming Services', 'Today'))

    def test_once_under_way_the_header_points_at_the_stream(self):
        now = self.at(20, 10)
        s = pick_next_broadcast(self.playlist(ended_530=True), now)
        self.assertEqual(multi_labels(s, now), ("Today's Services", 'Watch on YouTube'))
        strip = services_strip(day_services(s), now)
        self.assertIn('>Now<', strip)
        self.assertIn('8:00 PM', strip)
        self.assertIn('11:00 PM', strip)

    def test_a_private_broadcast_is_not_advertised(self):
        s = pick_next_broadcast(self.playlist(private_800=True), self.at(12))
        self.assertEqual([x['id'] for x in day_services(s)], ['k530', 'm1100'])

    def test_the_sunday_after_is_not_part_of_the_evening(self):
        s = pick_next_broadcast(self.playlist(), self.at(12))
        self.assertNotIn('sun', [x['id'] for x in day_services(s)])
        sunday = pick_next_broadcast(self.playlist(), self.at(9, day=datetime.date(2026, 12, 27)))
        self.assertEqual(day_services(sunday), [sunday])        # an ordinary Sunday: one service

    def test_the_code_goes_to_the_next_service_before_it_starts(self):
        now = self.at(12)
        s = pick_next_broadcast(self.playlist(), now)
        s['thumb_uri'] = 'data:image/png;base64,AA=='
        with mock.patch('generate_service_ad.build_qr_data_uri', side_effect=lambda url, scale=4: 'qr:' + url):
            html = build_html(s, {'title': 'FCCLA', 'handle': '@fccla', 'id': 'UC1'}, now)
        self.assertIn('qr:https://www.youtube.com/watch?v=k530', html)
        self.assertNotIn('sub_confirmation', html)
        self.assertIn('Scan to Watch', html)
        self.assertIn('Upcoming Services', html)
        self.assertIn('5:30 PM', html)
        self.assertIn("A Children's Christmas Eve", html)

    def test_service_name_strips_the_series(self):
        self.assertEqual(service_name('Christmas Eve || Candlelight Service'), 'Candlelight Service')
        self.assertEqual(service_name('Sunday Service || Advent 4 || A Door ~ Love'), 'A Door ~ Love')
        self.assertEqual(service_name('Sunday Service || The Door of Christmastide'), 'The Door of Christmastide')
        self.assertEqual(service_name('Sunday Worship'), 'Sunday Worship')
        self.assertEqual(service_name(None), '')


if __name__ == '__main__':
    unittest.main()
