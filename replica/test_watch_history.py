"""Isolated multi-device history protocol and storage regressions."""
import concurrent.futures
import json
import os
import tempfile
import time
import unittest
import uuid

_TMP = tempfile.TemporaryDirectory(prefix="tvk-history-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
from fastapi.testclient import TestClient
from server.main import app
from server import appusers, db, settings_service, watch_history


class WatchHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        token = cls.client.post("/admin/api/login", json={"username": "admin", "password": "admin888"}).json()["token"]
        cls.admin = {"Authorization": "Bearer " + token}

    def setUp(self):
        settings_service.reset(["app_history_limit"])
        self.user, _ = appusers.register("history_" + uuid.uuid4().hex[:12], "password123")
        self.headers = {"Authorization": "Bearer " + appusers.issue_session(self.user["id"])["token"]}
        self.at = time.time_ns() // 1_000_000 - 1_000_000

    def change(self, vid="vid-1", position=1000, at=None, op="put", **metadata):
        self.at += 10
        change = {"op": op, "at": at or self.at, "mutation": uuid.uuid4().hex}
        if op != "clear":
            change["vid"] = vid
        if op == "put":
            change["record"] = {"title": "观看测试作品", "cid": "album-" + vid,
                                "position": position, "duration": 100000, **metadata}
        return change

    def read(self, since="", headers=None):
        return self.client.get("/api/v1/app/history", params={"since": since}, headers=headers or self.headers)

    def write(self, changes, since=""):
        response = self.client.post("/api/v1/app/history", headers=self.headers, json={"since": since, "changes": changes})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_one_work_replaces_episodes_and_blocks_late_writes_after_delete(self):
        one = self.change('one', cid='show', position=72000)
        offline = self.change('offline', cid='show')
        two = self.change('two', cid='show', position=0)
        first = self.write([one])
        next_ep = self.write([two], first['cursor'])
        self.assertEqual(next_ep['ids'], ['two'])
        self.assertEqual(next_ep['items'][0]['position'], 0)
        stale = self.write([offline, one], next_ep['cursor'])
        self.assertEqual(stale['items'][0]['vid'], 'two')
        self.assertEqual(stale['cursor'], next_ep['cursor'])
        extra = self.change('extra', cid='show', clip=True)
        self.assertEqual(self.write([extra, two])['ids'], ['extra'])
        self.assertEqual(self.write([self.change('extra', op='delete'), offline, one])['ids'], [])
        self.assertEqual(self.write([self.change('one', cid='show', position=0)])['ids'], ['one'])
        # Offline switch followed by deletion before the new episode was uploaded.
        self.assertEqual(self.write([{**self.change('three', op='delete'), 'cid': 'show'}])['ids'], [])
        self.assertEqual(self.write([two])['ids'], [])
        self.assertEqual(self.write([self.change('a', cid=''), self.change('b', cid='')])['ids'], ['b', 'a'])

    def test_play_device_is_optional_and_limited_to_history_device_classes(self):
        self.assertTrue(self.read().json()['play_device'])
        old = self.write([self.change()])
        self.assertNotIn('playDevice', old['items'][0])
        self.assertTrue(self.read(old['cursor']).json()['play_device'])
        for device in ('phone', 'tv', 'desktop'):
            response = self.write([self.change(playDevice=device)])
            self.assertEqual(response['items'][0]['playDevice'], device)
        for invalid in ('', 'custom device name', None, False, ['phone'], {}):
            with self.assertRaises(ValueError):
                watch_history.validate_changes([self.change(playDevice=invalid)])
        favorite = {'op': 'put', 'at': self.at, 'key': 'c:work', 'mutation': 'favorite',
                    'record': {'cid': 'work', 'title': '作品', 'playDevice': 'tv'}}
        with self.assertRaises(ValueError):
            watch_history.validate_changes([favorite], favorites=True)
        self.assertNotIn('play_device', watch_history.sync(self.user['id'], favorites=True))

    def test_confirmation_revision_protects_changed_work_and_same_vid_on_clear(self):
        original = self.write([self.change('one', cid='show'), self.change('old')])
        through = original['cursor']
        other = self.write([self.change('two', position=0, cid='show')], through)
        # Pending operations can be replayed after a startup GET advanced since.
        delete = {**self.change('one', op='delete'), 'cid': 'show', 'through': through}
        kept = self.write([delete], other['cursor'])
        self.assertEqual(kept['cursor'], other['cursor'])
        self.assertEqual(kept['items'][0]['vid'], 'two')
        self.assertEqual(kept['acked'], [delete['mutation']])
        back = self.write([self.change('one', cid='show', position=0)])
        delayed = self.change('one', cid='show', position=3000)
        removed = self.change('old', position=17000)
        clear = {**self.change(op='clear'), 'through': through}
        after = self.write([clear], back['cursor'])
        self.assertEqual(after['ids'], ['one'])
        self.assertEqual(after['items'][0]['position'], 0)
        self.assertEqual(self.write([clear], after['cursor'])['cursor'], after['cursor'])
        # A stale clear must neither block newer progress on the protected
        # work nor permit an older write to bring the deleted work back.
        replay = self.write([delayed, removed])
        self.assertEqual(replay['ids'], ['one'])
        self.assertEqual(replay['items'][0]['position'], 3000)
        self.assertEqual(self.write([{**self.change(op='clear'), 'through': replay['cursor']}])['ids'], [])

    def test_confirmation_rejects_malformed_and_ignores_unrelated_snapshot(self):
        initial = self.write([self.change('one')])
        for op in ('delete', 'clear'):
            foreign = {**self.change('one', op=op), 'through': uuid.uuid4().hex + ':1:50'}
            kept = self.write([foreign], initial['cursor'])
            self.assertEqual(kept['cursor'], initial['cursor'])
            self.assertEqual(kept['items'][0]['vid'], 'one')
        for op, value in [('put', initial['cursor']), ('delete', 42), ('clear', ''), ('clear', 'a:-1:5')]:
            change = {**self.change('one', op=op), 'through': value}
            response = self.client.post('/api/v1/app/history', headers=self.headers, json={'changes': [change]})
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.read().json()['cursor'], initial['cursor'])

    def test_legacy_work_migration_invalidates_old_cursors_once(self):
        first = self.write([self.change('first', cid='show')])
        with db.cursor() as cur:
            cur.execute('DROP INDEX ux_watch_work')
            cur.execute('ALTER TABLE app_watch_history DROP COLUMN content_key')
            cur.execute('INSERT INTO app_watch_history VALUES(?,?,?,?,?,?)',
                        (self.user['id'], 'latest', json.dumps({'cid': 'show', 'vid': 'latest', 'position': 0, 'clip': True}),
                         self.at + 1, 'newest', 2))
        db.init_db(seed=False)
        snapshot = self.read(first['cursor']).json()
        self.assertTrue(snapshot['full'])
        self.assertEqual(snapshot['ids'], ['latest'])
        db.init_db(seed=False)
        self.assertTrue(self.read(snapshot['cursor']).json()['unchanged'])

    def test_migration_keeps_latest_watch_per_account_even_when_it_is_zero(self):
        other, _ = appusers.register('other_' + uuid.uuid4().hex[:12], 'password123')
        first, second = self.user['id'], other['id']
        old = {user: watch_history.sync(user)['cursor'] for user in (first, second)}
        with db.cursor() as cur:
            cur.execute('DROP INDEX ux_watch_work')
            cur.execute('ALTER TABLE app_watch_history DROP COLUMN content_key')
            # Deliberately insert episodes out of sequence, including two
            # standalone videos sharing the same title as the series.
            for user in (first, second):
                order = ['e3', 'e1', 'e2'] if user == first else ['e1', 'e2', 'e3']
                for idx, vid in enumerate(['e2', 'solo1', 'e3', 'solo2', 'e1']):
                    episode = vid.startswith('e')
                    stamp = self.at + (order.index(vid) if episode else idx + 3)
                    row = {'vid': vid, 'title': '同名作品', 'position': 0 if vid == order[-1] else 72000,
                           'duration': 100000, 'at': stamp}
                    if episode:
                        row['cid'] = 'show'
                    cur.execute('INSERT INTO app_watch_history VALUES(?,?,?,?,?,?)',
                                (user, vid, json.dumps(row), stamp, 'm' + vid, 1))
                cur.execute('UPDATE app_watch_history_state SET revision=1 WHERE user_id=?', (user,))
        db.init_db(seed=False)
        for user, expected in ((first, 'e2'), (second, 'e3')):
            snapshot = watch_history.sync(user, since=old[user])
            self.assertTrue(snapshot['full'])
            self.assertEqual(snapshot['ids'], ['solo2', 'solo1', expected])
            self.assertEqual(snapshot['items'][-1]['position'], 0)
            with db.cursor() as cur:
                rows = cur.execute('SELECT vid FROM app_watch_history WHERE user_id=? AND content_key=?',
                                   (user, 'c:show')).fetchall()
                self.assertEqual([row['vid'] for row in rows], [expected])
        late = self.change('e1', position=72000, at=self.at + 1, cid='show')
        self.assertEqual(self.write([late])['ids'], ['solo2', 'solo1', 'e2'])
        switched = self.write([self.change('e1', position=0, cid='show')])
        self.assertEqual(switched['ids'], ['e1', 'solo2', 'solo1'])
        self.assertEqual(switched['items'][0]['position'], 0)
        self.assertEqual(watch_history.sync(second)['ids'], ['solo2', 'solo1', 'e3'])

    def test_favorites_isolation_delta_validation_delete_and_clear(self):
        path = '/api/v1/app/favorites'
        self.assertEqual(self.client.get(path).status_code, 401)
        def write(*changes, since=''):
            r = self.client.post(path, headers=self.headers, json={'changes': changes, 'since': since})
            self.assertEqual(r.status_code, 200, r.text)
            return r.json()
        item = {'key': 'c:show', 'mutation': 'm1', 'at': self.at, 'op': 'put', 'record': {'cid': 'show', 'title': '剧'}}
        video = {'key': 'v:single', 'mutation': 'm2', 'at': self.at + 1, 'op': 'put', 'record': {'vid': 'single', 'title': '片'}}
        initial = write(item, video)
        self.assertEqual(initial['limit'], 500)
        self.assertEqual(initial['ids'], ['v:single', 'c:show'])
        self.assertEqual(initial['items'][1]['addedAt'], self.at)
        self.assertEqual(self.read().json()['ids'], [])
        self.assertEqual(write(item, video)['cursor'], initial['cursor'])
        other, _ = appusers.register('other_' + uuid.uuid4().hex[:12], 'password123')
        auth = {'Authorization': 'Bearer ' + appusers.issue_session(other['id'])['token']}
        self.assertEqual(self.client.get(path, headers=auth).json()['ids'], [])
        for bad in [{**item, 'key': 'c:other'}, {**video, 'record': {'title': 'X', 'position': 30, 'vid': 'single'}}]:
            self.assertEqual(self.client.post(path, headers=self.headers, json={'changes': [bad]}).status_code, 400)
        delta = write({'key': 'c:show', 'mutation': 'm3', 'at': self.at + 2, 'op': 'delete'}, since=initial['cursor'])
        self.assertEqual(delta['ids'], ['v:single'])
        self.assertEqual(delta['items'], [])
        self.assertEqual(write(item)['ids'], ['v:single'])
        self.assertEqual(write({'mutation': 'm4', 'at': self.at + 3, 'op': 'clear'}, video, item)['ids'], [])
        self.assertEqual(write({**item, 'mutation': 'm5', 'at': self.at + 4})['ids'], ['c:show'])

    def test_account_isolation_authentication_and_no_parse_quota(self):
        for method in ("GET", "POST"):
            self.assertEqual(self.client.request(method, "/api/v1/app/history").status_code, 401)
            self.assertEqual(self.client.request(method, "/api/v1/app/history", headers=self.admin).status_code, 401)
        before = db.row("SELECT COUNT(*) n FROM parse_records")["n"]
        self.write([self.change()])
        other, _ = appusers.register("other_" + uuid.uuid4().hex[:12], "password123")
        headers = {"Authorization": "Bearer " + appusers.issue_session(other["id"])["token"]}
        self.assertEqual(self.read(headers=headers).json()["items"], [])
        self.assertEqual(db.row("SELECT COUNT(*) n FROM parse_records")["n"], before)
        db.execute("UPDATE app_users SET expire_at=1 WHERE id=?", (self.user["id"],))
        self.assertEqual(self.read().status_code, 200)

    def test_cross_device_delta_unchanged_and_compact_payload(self):
        baseline = self.write([self.change("v1"), self.change("v2")])
        token_b = appusers.issue_session(self.user["id"], device_id="device-b")["token"]
        b = self.read(headers={"Authorization": "Bearer " + token_b}).json()
        self.assertEqual(b["ids"], ["v2", "v1"])
        unchanged = self.read(baseline["cursor"])
        self.assertTrue(unchanged.json()["unchanged"])
        self.assertNotIn("items", unchanged.json())
        self.assertLess(len(unchanged.content), 180)
        self.write([self.change("v1", 45678)])
        delta = self.read(b["cursor"]).json()
        self.assertFalse(delta["full"])
        self.assertEqual([r["vid"] for r in delta["items"]], ["v1"])
        self.assertEqual(delta["ids"], ["v1", "v2"])
        self.assertEqual(delta["items"][0]["position"], 45678)
        self.assertEqual(self.read().headers["cache-control"], "private, no-store")

    def test_default_limit_and_configurable_increase_decrease(self):
        for start in range(0, 64, 32):
            self.write([self.change(f"v{i}") for i in range(start, start + 32)])
        data = self.read().json()
        self.assertEqual(data["limit"], 50)
        self.assertEqual(len(data["items"]), 50)
        self.assertEqual(data["ids"][0], "v63")
        self.assertEqual(data["ids"][-1], "v14")
        response = self.client.patch("/admin/api/system-settings", headers=self.admin, json={"app_history_limit": 3})
        self.assertEqual(response.status_code, 200, response.text)
        reduced = self.read(data["cursor"]).json()
        self.assertEqual(reduced["ids"], ["v63", "v62", "v61"])
        self.assertEqual(db.row("SELECT COUNT(*) n FROM app_watch_history WHERE user_id=?", (self.user["id"],))["n"], 3)
        settings_service.update({"app_history_limit": 75})
        increased = self.read(reduced["cursor"]).json()
        self.assertEqual(increased["limit"], 75)
        self.assertNotIn("unchanged", increased)
        for value in (0, 1001, "bad"):
            self.assertEqual(self.client.patch("/admin/api/system-settings", headers=self.admin,
                json={"app_history_limit": value}).status_code, 400)

    def test_rewind_newest_wins_and_retries_do_not_advance_cursor(self):
        old = self.change(position=80000)
        first = self.write([old])
        retried = self.write([old], first["cursor"])
        self.assertEqual(first["cursor"], retried["cursor"])
        new = self.change(position=1200)
        second = self.write([new])
        stale = self.write([old], second["cursor"])
        self.assertEqual(stale["items"][0]["position"], 1200)
        self.assertEqual(stale["cursor"], second["cursor"])
        self.assertEqual(stale["acked"], [old["mutation"]])
        zero = self.write([self.change(position=0)])
        self.assertEqual(zero["items"][0]["position"], 0)

    def test_delete_clear_and_eviction_cannot_be_undone_by_old_writes(self):
        old = self.change()
        first = self.write([old])
        delete = self.change(op="delete")
        removed = self.write([delete], first["cursor"])
        self.assertEqual(removed["ids"], [])
        self.assertEqual(self.write([old])["ids"], [])
        recent = self.change()
        self.assertEqual(len(self.write([recent])["ids"]), 1)
        clear = self.change(op="clear")
        cleared = self.write([clear])
        self.assertEqual(self.write([recent, old])["ids"], [])
        self.assertEqual(self.write([clear])["cursor"], cleared["cursor"])
        self.assertEqual(len(self.write([self.change()])["ids"]), 1)
        settings_service.update({"app_history_limit": 1})
        old2 = self.change("v2")
        self.write([old2, self.change("v3")])
        self.assertEqual(self.write([old2])["ids"], ["v3"])

    def test_tombstone_storage_is_bounded_and_watermark_blocks_old_retries(self):
        settings_service.update({"app_history_limit": 1})
        old = self.change("v0")
        self.write([old])
        for start in range(1, 257, 32):
            self.write([self.change(f"v{i}") for i in range(start, start + 32)])
        count = db.row("SELECT COUNT(*) n FROM app_watch_history_deleted WHERE user_id=?", (self.user["id"],))["n"]
        self.assertLessEqual(count, 200)
        self.assertEqual(self.write([old])["ids"], ["v256"])

    def test_concurrent_writes_stay_bounded_and_persist_on_restart(self):
        operations = [self.change(f"v{i}") for i in range(80)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda c: watch_history.sync(self.user["id"], changes=watch_history.validate_changes([c])), operations))
        data = self.read().json()
        self.assertEqual(len(data["items"]), 50)
        self.assertEqual(data["ids"][0], "v79")
        db.init_db(seed=False)
        self.assertTrue(self.read(data["cursor"]).json()["unchanged"])
        appusers.delete(self.user["id"])
        for table in ("app_watch_history", "app_watch_history_state", "app_watch_history_deleted"):
            self.assertEqual(db.row(f"SELECT COUNT(*) n FROM {table} WHERE user_id=?", (self.user["id"],))["n"], 0)

    def test_validation_is_atomic_and_limits_payloads(self):
        first = self.write([self.change()])
        for invalid in ([self.change(), {"op": "bad"}], [self.change(position=-1)],
                [self.change(position=True)], [self.change(title="")], [self.change(description="do not sync")],
                [self.change(vid="../bad")], [self.change(title="x" * 301)],
                [self.change() for _ in range(33)]):
            response = self.client.post("/api/v1/app/history", headers=self.headers, json={"changes": invalid})
            self.assertEqual(response.status_code, 400, response.text)
            self.assertTrue(self.read(first["cursor"]).json()["unchanged"])
        response = self.client.post("/api/v1/app/history", headers=self.headers, content=b"x" * (256 * 1024 + 1))
        self.assertEqual(response.status_code, 413)
        self.assertEqual(self.client.post("/api/v1/app/history", headers=self.headers, content=b"[").status_code, 400)
        for since in ("bad", first["cursor"].replace(":1:", ":999999:")):
            self.assertTrue(self.read(since).json()["full"])

    def test_gzip_large_responses_and_completion_normalization(self):
        self.write([self.change(f"v{i}", 200000, cover="https://example.test/poster.jpg") for i in range(20)])
        response = self.read()
        self.assertEqual(response.headers["content-encoding"], "gzip")
        self.assertTrue(all(r["position"] == 100000 and r["completed"] for r in response.json()["items"]))
        uncompressed = self.read(headers={**self.headers, "Accept-Encoding": "gzip;q=0"})
        self.assertNotIn("content-encoding", uncompressed.headers)
        self.assertLess(int(response.headers["content-length"]), len(uncompressed.content) // 2)
        future = self.write([self.change("future", at=2**53-1)])
        row = next(r for r in future["items"] if r["vid"] == "future")
        self.assertLessEqual(row["at"], future["server_time"] + 1000)

    def test_immediate_rewatch_after_another_device_deleted_ahead_of_server_time(self):
        self.write([self.change('first', cid='show')])
        removal = self.change('first', op='delete', at=time.time_ns() // 1_000_000 + 750)
        removed = self.write([removal])
        snapshot = self.read().json()
        self.assertEqual(snapshot['ids'], [])
        self.assertEqual(snapshot['write_after'], removal['at'])
        self.assertEqual(self.read(removed['cursor']).json()['write_after'], removal['at'])
        fresh = self.change('next', cid='show', position=0, at=snapshot['write_after'] + 1)
        self.assertEqual(self.write([fresh])['ids'], ['next'])

    def test_clear_barrier_allows_a_fresh_watch_immediately_after_sync(self):
        clear = self.change(op="clear", at=time.time_ns() // 1_000_000 + 500)
        data = self.write([clear])
        self.assertEqual(data["write_after"], clear["at"])
        fresh = self.write([self.change(at=data["write_after"] + 1)])
        self.assertEqual(fresh["ids"], ["vid-1"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
