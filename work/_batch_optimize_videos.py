# -*- coding: utf-8 -*-
"""Batch-optimize existing videos in static/uploads (ffmpeg 720p H.264).
Keeps DB in sync when a filename extension changes (.mov/.webm → .mp4).

Usage:
  python work/_batch_optimize_videos.py           # dry-run
  python work/_batch_optimize_videos.py --apply   # rewrite files
Env: CRM_APPLY=1, CRM_BASE=path
"""
import os, sys, time

BASE = os.environ.get('CRM_BASE') or (
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))) if '__file__' in globals()
    else os.path.expanduser('~/crm-master')
)
if not os.path.isdir(os.path.join(BASE, 'static', 'uploads')):
    BASE = os.path.expanduser('~/crm-master')
sys.path.insert(0, BASE)
os.chdir(BASE)

APPLY = ('--apply' in sys.argv) or os.environ.get('CRM_APPLY') == '1'
UP = os.path.join(BASE, 'static', 'uploads')
VID = {'.mp4', '.mov', '.webm', '.m4v'}

# tables that store upload filenames which may be videos
DB_RENAME_TABLES = ('fault_video', 'cylinder_failure_video', 'opdracht_video')


def rename_in_db(old, new):
    import sqlite3
    db = os.path.join(BASE, 'instance', 'werkplaats.db')
    c = sqlite3.connect(db)
    try:
        for t in DB_RENAME_TABLES:
            try:
                c.execute(f'UPDATE {t} SET filename=? WHERE filename=?', (new, old))
            except Exception as e:
                print('  db err', t, e)
        c.commit()
    finally:
        c.close()


def main():
    from utils import _optimize_video
    if not os.path.isdir(UP):
        print('no uploads dir', UP)
        return
    files = [f for f in os.listdir(UP)
             if os.path.splitext(f)[1].lower() in VID
             and not f.endswith('.tmp.mp4')
             and os.path.isfile(os.path.join(UP, f))]
    # leftover tmp from an interrupted transcode
    for f in os.listdir(UP):
        if f.endswith('.tmp.mp4'):
            try:
                os.remove(os.path.join(UP, f))
                print('removed leftover', f)
            except Exception:
                pass
    print(f'video candidates: {len(files)}  apply={APPLY}')
    before = after = 0
    changed = 0
    errors = 0
    t0 = time.time()
    for i, fn in enumerate(sorted(files), 1):
        p = os.path.join(UP, fn)
        if not os.path.isfile(p):
            continue
        sz0 = os.path.getsize(p)
        before += sz0
        if not APPLY:
            after += sz0
            if sz0 > 3_000_000:
                print(f'  would optimize {fn}: {sz0/1e6:.1f} MB')
            continue
        try:
            new = _optimize_video(p)
            target = os.path.join(UP, new) if new else p
            sz1 = os.path.getsize(target) if os.path.exists(target) else sz0
            after += sz1
            if new and new != fn:
                rename_in_db(fn, new)
            if sz1 < sz0 * 0.9 or new:
                changed += 1
                print(f'  [{i}/{len(files)}] {fn}: {sz0/1e6:.1f} -> {sz1/1e6:.1f} MB'
                      + (f'  => {new}' if new and new != fn else ''))
        except Exception as e:
            errors += 1
            after += sz0
            print('  ERR', fn, e)
        if i % 20 == 0:
            print(f'  ... {i}/{len(files)}  elapsed {time.time()-t0:.0f}s')
    print(f'done in {time.time()-t0:.1f}s  files={len(files)} changed={changed} errors={errors}')
    print(f'size {before/1e6:.1f} MB -> {after/1e6:.1f} MB  saved {(before-after)/1e6:.1f} MB')

if __name__ == '__main__':
    main()
