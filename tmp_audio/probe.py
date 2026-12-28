"""One-off: read the Dec 27 video's times. Changes nothing."""
import sys, time
sys.path.insert(0, 'Youtube Processing')
import check_timestamps as ct
import update_youtube_stream as updater
yt = updater.get_youtube_service() or sys.exit(1)
for i in range(3):
    s = ct.fetch_video(yt, 'DK7LKM5XjcM')
    print('READ', [(ct.stamp(t), n[:45]) for t, n in ct.chapters(s['description'])][14:], len(s['description']), flush=True)
    time.sleep(8)
