"""Bounded per-account collections. SQL identifiers come only from the two layouts below."""
from __future__ import annotations

import json
import time
import uuid

from . import db


def content_key(record, vid):
    return 'c:' + record['cid'] if record.get('cid') else 'v:' + vid


def migrate_history(cur):
    if cur.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='ux_watch_work'").fetchone():
        return
    cur.execute('BEGIN IMMEDIATE')
    if 'content_key' not in {row['name'] for row in cur.execute('PRAGMA table_info(app_watch_history)')}:
        cur.execute('ALTER TABLE app_watch_history ADD COLUMN content_key TEXT NOT NULL DEFAULT \'\'')
    # Rows are newest first. Keep the last watch across all playlists.
    for user, in cur.execute('SELECT DISTINCT user_id FROM app_watch_history').fetchall():
        keep = {}
        rows = cur.execute('SELECT vid,record_json FROM app_watch_history WHERE user_id=? '
                           'ORDER BY watched_at DESC,mutation DESC,vid', (user,)).fetchall()
        for vid, raw in rows:
            record = json.loads(raw)
            key = content_key(record, vid)
            keep.setdefault(key, vid)
        for key, vid in keep.items():
            cur.execute('UPDATE app_watch_history SET content_key=? WHERE user_id=? AND vid=?', (key, user, vid))
        cur.execute("DELETE FROM app_watch_history WHERE user_id=? AND content_key=''", (user,))
        cur.execute('UPDATE app_watch_history_state SET generation=? WHERE user_id=?', (uuid.uuid4().hex, user))
    cur.execute('CREATE UNIQUE INDEX IF NOT EXISTS ux_watch_work ON app_watch_history(user_id,content_key)')


def sync(user_id, since, changes, limit, *, favorites):
    if favorites:
        table, ident, stamp, field = 'app_favorites', 'key', 'added_at', 'addedAt'
    else:
        table, ident, stamp, field = 'app_watch_history', 'vid', 'watched_at', 'at'
    with db.cursor() as cur:
        cur.execute('BEGIN IMMEDIATE')
        server_time = time.time_ns() // 1_000_000
        cur.execute(f'INSERT OR IGNORE INTO {table}_state(user_id,generation) VALUES(?,?)',
                    (user_id, uuid.uuid4().hex))
        state = dict(cur.execute(f'SELECT * FROM {table}_state WHERE user_id=?', (user_id,)).fetchone())
        revision = state['revision']
        try:
            generation, raw_rev, raw_limit = since.split(':')
            old_rev = int(raw_rev)
            full = generation != state['generation'] or not 0 <= old_rev <= revision
            same_limit = int(raw_limit) == limit
        except (ValueError, AttributeError):
            old_rev, full, same_limit = 0, True, False

        def tombstone(key, at, mutation):
            cur.execute(f'INSERT INTO {table}_deleted(user_id,{ident},{stamp},mutation) VALUES(?,?,?,?) '
                        f'ON CONFLICT(user_id,{ident}) DO UPDATE SET {stamp}=excluded.{stamp},mutation=excluded.mutation '
                        f'WHERE (excluded.{stamp},excluded.mutation)>({stamp},mutation)',
                        (user_id, key, at, mutation))

        def barrier(key):
            return cur.execute(f'SELECT * FROM {table}_deleted WHERE user_id=? AND {ident}=?',
                               (user_id, key)).fetchone()

        touched, acked = set(), []
        for change in changes:
            op, mutation = change['op'], change['mutation']
            at = min(change['at'], server_time + 1000)
            acked.append(mutation)
            # A startup GET may have advanced 'since' while a delete was
            # queued offline. Only remove rows in the confirmed snapshot.
            cutoff = revision
            if 'through' in change:
                snapshot, raw_cutoff, _ = change['through'].split(':')
                cutoff = int(raw_cutoff)
                if snapshot != state['generation'] or cutoff > revision:
                    full = True
                    continue
            if op == 'clear':
                if mutation == state['clear_mutation'] or (at, mutation) <= (state['clear_at'], state['clear_mutation']):
                    continue
                if cutoff < revision:
                    # Only the confirmed rows need tombstones. A global clear
                    # barrier would also discard delayed progress on newer rows.
                    full = True
                    keys = 'key' if favorites else 'content_key'
                    victims = cur.execute(f'SELECT {keys} FROM {table} WHERE user_id=? AND {stamp}<=? '
                                          'AND revision<=?', (user_id, at, cutoff)).fetchall()
                    if not victims:
                        continue
                    for row in victims:
                        tombstone(row[keys] if favorites else '!' + row[keys], at, mutation)
                else:
                    state['clear_at'], state['clear_mutation'] = at, mutation
                cur.execute(f'DELETE FROM {table} WHERE user_id=? AND {stamp}<=? AND revision<=?',
                            (user_id, at, cutoff))
                revision += 1
                continue
            entry = change[ident]
            touched.add(entry)
            if at <= max(state['clear_at'], state['floor_at']):
                continue
            current = cur.execute(f'SELECT * FROM {table} WHERE user_id=? AND {ident}=?', (user_id, entry)).fetchone()
            conflicts = [current, barrier(entry)]
            work = None
            key = entry
            if not favorites:
                key = content_key(change.get('record', change), entry)
                if op == 'delete' and current and not change.get('cid'):
                    key = current['content_key']  # Old clients sent only a VID.
                work = cur.execute('SELECT * FROM app_watch_history WHERE user_id=? AND content_key=?',
                                   (user_id, key)).fetchone()
                # '!' is outside the accepted VID alphabet, so legacy VID
                # tombstones and work-wide deletion barriers cannot collide.
                conflicts.extend([work, barrier('!' + key)])
                if work:
                    touched.add(work['vid'])
            if op == 'delete' and any(row and row['revision'] > cutoff for row in (current, work)):
                continue
            if any(row and (mutation == row['mutation'] or (at, mutation) <= (row[stamp], row['mutation']))
                   for row in conflicts):
                continue
            revision += 1
            if not favorites:
                cur.execute('DELETE FROM app_watch_history WHERE user_id=? AND content_key=?', (user_id, key))
            if op == 'delete':
                tombstone(entry, at, mutation)
                if not favorites and key.startswith('c:'):
                    tombstone('!' + key, at, mutation)
                cur.execute(f'DELETE FROM {table} WHERE user_id=? AND {ident}=?', (user_id, entry))
                continue
            payload = json.dumps({**change['record'], field: at}, ensure_ascii=False, separators=(',', ':'))
            if favorites:
                cur.execute('INSERT OR REPLACE INTO app_favorites(user_id,key,record_json,added_at,mutation,revision) '
                            'VALUES(?,?,?,?,?,?)', (user_id, entry, payload, at, mutation, revision))
            else:
                cur.execute('INSERT OR REPLACE INTO app_watch_history(user_id,vid,record_json,watched_at,mutation,revision,content_key) '
                            'VALUES(?,?,?,?,?,?,?)', (user_id, entry, payload, at, mutation, revision, key))
            cur.execute(f'DELETE FROM {table}_deleted WHERE user_id=? AND {ident}=?', (user_id, entry))

        order = f'ORDER BY {stamp} DESC,mutation DESC,{ident}'
        overflow = cur.execute(f'SELECT * FROM {table} WHERE user_id=? {order} LIMIT -1 OFFSET ?',
                               (user_id, limit)).fetchall()
        for row in overflow:
            key = row[ident] if favorites else '!' + row['content_key']
            tombstone(key, row[stamp], row['mutation'])
            cur.execute(f'DELETE FROM {table} WHERE user_id=? AND {ident}=?', (user_id, row[ident]))
        if overflow:
            revision += 1
        obsolete = cur.execute(f'SELECT * FROM {table}_deleted WHERE user_id=? {order} LIMIT -1 OFFSET ?',
                               (user_id, max(200, limit * 4))).fetchall()
        for row in obsolete:
            state['floor_at'] = max(state['floor_at'], row[stamp])
            cur.execute(f'DELETE FROM {table}_deleted WHERE user_id=? AND {ident}=?', (user_id, row[ident]))
        cur.execute(f'UPDATE {table}_state SET revision=?,clear_at=?,clear_mutation=?,floor_at=? WHERE user_id=?',
                    (revision, state['clear_at'], state['clear_mutation'], state['floor_at'], user_id))
        result = {'code': 0, 'cursor': f"{state['generation']}:{revision}:{limit}",
                  'limit': limit, 'server_time': server_time, 'guarded_removals': True}
        if not favorites:
            result['play_device'] = True
        # A deletion has no item timestamp in a snapshot. If the deleting
        # device was ahead of the server clock, a fresh rewatch on a second
        # device must still sort after the deletion, even on an empty sync.
        last_delete = cur.execute(f'SELECT MAX({stamp}) FROM {table}_deleted WHERE user_id=?',
                                  (user_id,)).fetchone()[0] or 0
        write_after = max(state['clear_at'], state['floor_at'], last_delete)
        if write_after:
            result['write_after'] = write_after
        if acked:
            result['acked'] = acked
        if not full and same_limit and old_rev == revision and not changes:
            return {**result, 'unchanged': True}
        rows = cur.execute(f'SELECT {ident},record_json,revision FROM {table} WHERE user_id=? {order}', (user_id,)).fetchall()
        return {**result, 'full': full, 'ids': [row[ident] for row in rows],
                'items': [json.loads(row['record_json']) for row in rows
                          if full or row['revision'] > old_rev or row[ident] in touched]}
