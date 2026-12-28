"""One-off: four corrected times on the Dec 27 video, approved by the owner."""
import sys
sys.path.insert(0, 'Youtube Processing')
import check_timestamps as ct
import update_youtube_stream as updater
V = 'DK7LKM5XjcM'
FIX = [('This Little Babe', '45:29', '44:58'), ('And the Glory of the Lord', '55:58', '53:17'),
       ('Good Christian Friends, Rejoice', '1:19:46', '1:14:57'), ('Linus and Lucy', '1:19:46', '1:17:40')]
yt = updater.get_youtube_service() or sys.exit(1)
snippet = ct.fetch_video(yt, V)
old = ct.chapters(snippet['description'])
print('BEFORE'); [print(ct.stamp(t), n) for t, n in old]
new, todo = [], list(FIX)
for t, n in old:
    for f in todo:
        if f[0] in n and t == int(ct.seconds(f[1])):
            t = int(ct.seconds(f[2])); todo.remove(f); break
    new.append((t, n))
if todo: sys.exit(f'Not as expected, nothing changed: {todo}')
times = [t for t, _ in new]
if any(b - a < 10 for a, b in zip(times, times[1:])): sys.exit('Not in order or too close, nothing changed')
ct.publish(yt, V, snippet, ct.with_chapters(snippet['description'], new))
after = ct.fetch_video(yt, V)
print('AFTER'); [print(ct.stamp(t), n) for t, n in ct.chapters(after['description'])]
print('times as wanted:', ct.chapters(after['description']) == new,
      '| rest unchanged:', after['description'] == ct.with_chapters(snippet['description'], new),
      '| title and tags unchanged:', all(after.get(k) == snippet.get(k) for k in ('title', 'tags', 'categoryId')))
