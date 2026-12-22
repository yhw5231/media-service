"""Isolated regression suite: pairing, quota, cache, audit and deployment discovery."""
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from datetime import datetime, timezone, timedelta

_TMP = tempfile.TemporaryDirectory(prefix="tvk-quota-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ.pop("TVK_REDIS_URL", None)
from fastapi.testclient import TestClient
from server.main import app
from server import db, appusers, cache, redis_cache
from server.authorization import _period, consume_quota, create_match
from deploy import classify, plan
from test_support import has_live_account, requires_live

@requires_live
class Features(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        login = cls.client.post('/admin/api/login', json={'username':'admin','password':'admin888'}).json()
        cls.admin = {'Authorization':'Bearer '+login['token']}

    def setUp(self):
        db.execute("DELETE FROM device_matches")
        db.execute("DELETE FROM parse_records")
        db.execute("DELETE FROM parse_cache")
        db.execute("DELETE FROM parse_tasks")
        db.execute("DELETE FROM service_settings")
        for user in db.rows("SELECT id FROM app_users"):
            appusers.delete(user['id'])
        self.user, _ = appusers.register('quota_user', 'password123', max_devices=3)
        self.user, _ = appusers.update(self.user['id'], {'parse_limit':10, 'quota_reset':'daily'})
        self.token = appusers.issue_session(self.user['id'])['token']
        self.headers = {'Authorization':'Bearer '+self.token}

    def bind(self, device='living-room'):
        match = self.client.post('/api/v1/parse/link', json={'vid':'r4102i95xzo','device_id':device}).json()['match']
        result = self.client.post('/api/v1/app/bind', headers=self.headers, json={'code':match['code']})
        self.assertEqual(result.status_code, 200, result.text)
        claimed = self.client.post('/api/v1/app/match/poll', json={'code':match['code'], 'poll_token':match['poll_token']})
        self.assertEqual(claimed.status_code, 200, claimed.text)
        return {'Authorization':'Bearer '+claimed.json()['token'], 'X-Device-Id':device}, match

    def test_registration_defaults_with_legacy_schema(self):
        # Upgraded SQLite files keep their original column DEFAULT clauses.
        legacy_columns = [(name, "INTEGER NOT NULL DEFAULT 0" if name == "parse_limit" else kind)
                          for name, kind in db.TABLE_EXTRA_COLUMNS['app_users']]
        with tempfile.TemporaryDirectory(prefix='tvk-legacy-') as directory:
            with patch.object(db, 'DB_PATH', os.path.join(directory, 'legacy.db')):
                with patch.dict(db.TABLE_EXTRA_COLUMNS, {'app_users': legacy_columns}):
                    db.init_db(seed=False)
                user, _ = appusers.register('new_defaults', 'password123')
                self.assertEqual((user['max_devices'], user['parse_limit'], user['quota_reset']), (3, 300, 'daily'))
                ok, quota = consume_quota(user)
                self.assertTrue(ok)
                self.assertEqual(quota['remaining'], 299)
                appusers.update(user['id'], {'max_devices': 2, 'parse_limit': 50, 'quota_reset': 'weekly'})
                db.init_db(seed=False)
                saved = appusers.get(user['id'])
                self.assertEqual((saved['max_devices'], saved['parse_limit'], saved['quota_reset']), (2, 50, 'weekly'))

    def test_admin_creation_defaults_and_explicit_overrides(self):
        result = self.client.post('/admin/api/app-users', headers=self.admin,
                                  json={'username': 'default_admin', 'password': 'password123'})
        self.assertEqual(result.status_code, 200, result.text)
        user = result.json()['user']
        self.assertEqual((user['max_devices'], user['quota']['limit'], user['quota']['reset']), (3, 300, 'daily'))
        result = self.client.post('/admin/api/app-users', headers=self.admin,
                                  json={'username': 'custom_admin', 'password': 'password123',
                                        'max_devices': 0, 'parse_limit': 0, 'quota_reset': 'monthly'})
        self.assertEqual(result.status_code, 200, result.text)
        user = result.json()['user']
        self.assertEqual((user['max_devices'], user['quota']['limit'], user['quota']['reset']), (0, 0, 'monthly'))

    def test_unauthorized_no_parser_no_charge(self):
        with patch('server.routers.official.call_vinfo', side_effect=AssertionError('must not parse')):
            for path in ['/api/v1/parse/link','/api/v1/parse/clipboard','/api/v1/parse/batch','/api/v1/gateway/vinfo','/api/v1/gateway/parse','/api/v1/gateway/batch','/getvinfo','/batchvinfo','/api/v1/play/vkey']:
                r=self.client.post(path,json={'vid':'r4102i95xzo','device_id':'unauth'})
                self.assertEqual(r.status_code,401,(path,r.text))
                self.assertEqual(r.json()['match']['expires_in'],1800)
        self.assertEqual(db.row('SELECT COUNT(*) c FROM parse_records')['c'],0)
        self.assertEqual(appusers.quota_status(self.user)['used'],0)

    def test_pair_claim_and_one_time(self):
        headers, match = self.bind()
        self.assertEqual(appusers.quota_status(self.user)['used'],0)
        self.assertEqual(self.client.post('/api/v1/app/bind', headers=self.headers,json={'code':match['code']}).status_code,403)
        self.assertEqual(self.client.post('/api/v1/app/match/poll',json={'code':match['code'],'poll_token':match['poll_token']}).status_code,401)
        r=self.client.post('/api/v1/parse/link',headers=headers,json={'vid':'r4102i95xzo','defn':'hd'})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.headers['X-Parse-Remaining'],'9')

    def test_poll_requires_private_token_and_expiry(self):
        match=create_match('device')
        self.assertEqual(self.client.post('/api/v1/app/match/poll',json={'code':match['code'],'poll_token':'wrong'}).status_code,401)
        db.execute('UPDATE device_matches SET expires_at=? WHERE code=?',(db.now()-1,match['code']))
        self.assertEqual(self.client.post('/api/v1/app/bind',headers=self.headers,json={'code':match['code']}).status_code,403)

    def test_pair_refresh_reuses_only_with_secret(self):
        first=create_match('device')
        self.assertEqual(create_match('device',first['poll_token'])['code'],first['code'])
        self.assertNotEqual(create_match('device')['code'],first['code'])

    def test_no_quota_cannot_bind(self):
        appusers.update(self.user['id'],{'parse_limit':0})
        match=create_match('device')
        r=self.client.post('/api/v1/app/bind',headers=self.headers,json={'code':match['code']})
        self.assertEqual(r.status_code,403)
        self.assertEqual(appusers.device_count(self.user['id']),0)

    def test_device_limit_and_ownership(self):
        headers,match=self.bind()
        other,_=appusers.register('other_user','password123')
        other,_=appusers.update(other['id'],{'parse_limit':5})
        other_token=appusers.issue_session(other['id'])['token']
        second=create_match('living-room')
        r=self.client.post('/api/v1/app/bind',headers={'Authorization':'Bearer '+other_token},json={'code':second['code']})
        self.assertEqual(r.status_code,403)
        appusers.update(self.user['id'],{'max_devices':1})
        third=create_match('extra')
        self.assertEqual(self.client.post('/api/v1/app/bind',headers=self.headers,json={'code':third['code']}).status_code,403)
        self.assertEqual(appusers.quota_status(self.user)['used'],0)

    def test_cache_both_charge_and_record(self):
        headers,_=self.bind()
        a=self.client.post('/api/v1/parse/link',headers=headers,json={'vid':'r4102i95xzo','defn':'hd'})
        b=self.client.post('/api/v1/parse/link',headers=headers,json={'vid':'r4102i95xzo','defn':'hd'})
        self.assertEqual(a.status_code,200,a.text)
        self.assertTrue(b.json()['cached'])
        rows=db.rows('SELECT * FROM parse_records ORDER BY id')
        self.assertEqual([r['cache_hit'] for r in rows],[0,1])
        self.assertTrue(all(r['user_id']==self.user['id'] and r['device_id']=='living-room' and r['title'] and r['status']=='success' and r['charged']==1 for r in rows))
        self.assertEqual(appusers.quota_status(self.user)['used'],2)

    def test_invalid_and_exception_record(self):
        headers,_=self.bind()
        invalid=self.client.post('/api/v1/parse/link',headers=headers,json={'share_text':'???'})
        self.assertEqual(invalid.status_code,400)
        with patch('server.routers.official.call_vinfo', side_effect=RuntimeError('upstream exploded')):
            r=self.client.post('/api/v1/parse/link',headers=headers,json={'vid':'r4102i95xzo','force':True})
        self.assertEqual(r.status_code,500,r.text)
        rows=db.rows('SELECT * FROM parse_records ORDER BY id')
        self.assertTrue(all(r['status']=='failed' for r in rows))
        self.assertIn('RuntimeError: upstream exploded',rows[1]['error'])
        self.assertEqual(appusers.quota_status(self.user)['used'],2)

    def test_batch_atomic_reservation(self):
        headers,_=self.bind()
        appusers.update(self.user['id'],{'parse_limit':1})
        r=self.client.post('/api/v1/parse/batch',headers=headers,json={'items':['r4102i95xzo','v0034grsdx1']})
        self.assertEqual(r.status_code,429,r.text)
        self.assertEqual(appusers.quota_status(self.user)['used'],0)
        appusers.update(self.user['id'],{'parse_limit':2})
        r=self.client.post('/api/v1/parse/batch',headers=headers,json={'items':['r4102i95xzo','v0034grsdx1']})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(db.row('SELECT COUNT(*) c FROM parse_records')['c'],2)
        self.assertEqual(appusers.quota_status(self.user)['remaining'],0)
        self.assertEqual(self.client.post('/getvinfo?vid=r4102i95xzo',headers=headers).status_code,429)

    def test_concurrent_quota_never_overdraws(self):
        with ThreadPoolExecutor(max_workers=12) as pool:
            results=list(pool.map(lambda _: consume_quota(self.user)[0],range(40)))
        self.assertEqual(sum(results),10)
        self.assertEqual(appusers.quota_status(self.user)['used'],10)

    def test_reset_all_rules_and_boundaries(self):
        tz=timezone(timedelta(hours=8))
        for rule in ('daily','weekly','monthly'):
            appusers.update(self.user['id'],{'quota_reset':rule})
            consume_quota(self.user,2)
            db.execute("UPDATE app_users SET quota_period='old' WHERE id=?",(self.user['id'],))
            q=appusers.quota_status(self.user)
            self.assertEqual(q['used'],0)
            self.assertEqual(q['reset'],rule)
        ts=lambda text:int(datetime.fromisoformat(text).replace(tzinfo=tz).timestamp())
        self.assertEqual(_period('weekly',ts('2027-01-03T23:59:59')),'2026-W53')
        self.assertEqual(_period('weekly',ts('2027-01-04T00:00:00')),'2027-W01')
        self.assertEqual(_period('monthly',ts('2026-12-31T23:59:59')),'2026-12')
        self.assertEqual(_period('monthly',ts('2027-01-01T00:00:00')),'2027-01')

    def test_stale_public_data_does_not_reset_usage(self):
        stale=dict(self.user)
        consume_quota(self.user)
        self.assertEqual(appusers.quota_status(stale)['used'],1)
        appusers.public(stale)
        self.assertEqual(appusers.quota_status(stale)['used'],1)

    def test_history_is_private_and_filters(self):
        headers,_=self.bind()
        self.client.post('/api/v1/parse/link',headers=headers,json={'vid':'r4102i95xzo'})
        self.assertEqual(self.client.get('/api/v1/parse/history').status_code,401)
        rows=self.client.get('/api/v1/parse/history',headers=headers).json()['items']
        self.assertEqual(len(rows),1)
        other,_=appusers.register('other_user','password123')
        t=appusers.issue_session(other['id'])['token']
        self.assertEqual(self.client.get('/api/v1/parse/history',headers={'Authorization':'Bearer '+t}).json()['items'],[])
        self.assertEqual(self.client.get('/admin/api/parse-records').status_code,401)
        r=self.client.get('/admin/api/parse-records?keyword=living-room&status=success&cache_hit=0',headers=self.admin)
        self.assertEqual(r.json()['total'],1,r.text)

    def test_admin_config_and_manual_reset(self):
        self.assertEqual(self.client.post('/admin/api/storage',json={'cache_backend':'sqlite'}).status_code,401)
        r=self.client.post('/admin/api/storage',headers=self.admin,json={'cache_backend':'sqlite'})
        self.assertEqual(r.status_code,200,r.text)
        self.assertTrue(self.client.get('/admin/api/storage',headers=self.admin).json()['initialized'])
        consume_quota(self.user)
        r=self.client.post('/admin/api/app-users/'+str(self.user['id'])+'/quota-reset',headers=self.admin)
        self.assertEqual(r.json()['quota']['used'],0,r.text)
        self.assertIsNone(appusers.update(self.user['id'],{'parse_limit':-1})[0])
        self.assertIsNone(appusers.update(self.user['id'],{'quota_reset':'bad'})[0])

    def test_gateway_internal_play_does_not_double_charge(self):
        headers,_=self.bind()
        r=self.client.post('/api/v1/gateway/vinfo',headers=headers,json={'vid':'r4102i95xzo','defn':'hd'})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['code'],0,r.text)
        self.assertEqual(appusers.quota_status(self.user)['used'],1)
        self.assertEqual(db.row('SELECT COUNT(*) c FROM parse_records')['c'],1)

    def test_raw_play_and_revocation(self):
        headers,_=self.bind()
        r=self.client.get('/getvinfo?vid=r4102i95xzo&otype=xml',headers=headers)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(db.row('SELECT status FROM parse_records')['status'],'success')
        appusers.set_device_status(appusers.get_user_device(self.user['id'],'living-room')['id'],0)
        self.assertEqual(self.client.get('/getvinfo?vid=r4102i95xzo',headers=headers).status_code,401)

    def test_redis_cache_ttl_isolation_and_failure(self):
        import fakeredis
        fake=fakeredis.FakeRedis(decode_responses=True)
        db.execute("INSERT INTO service_settings(key,value) VALUES('redis_url','redis://unused:6379/0')")
        with patch.object(redis_cache,'client',return_value=fake):
            fake.set('unrelated','keep')
            self.assertTrue(cache.put('parse','test',{'code':0},defn='hd',ttl=10))
            self.assertIsNone(cache.get('parse','test','shd'))
            self.assertIsNotNone(cache.get('parse','test','hd'))
            self.assertEqual(cache.stats()['hits'],1)
            self.assertEqual(cache.list_cache()['total'],1)
            keys=list(fake.scan_iter(match=redis_cache.PREFIX+'*'))
            self.assertGreater(fake.ttl(keys[0]),0)
            cache.purge(expired_only=False)
            self.assertEqual(fake.get('unrelated'),'keep')
            self.assertEqual(cache.list_cache()['total'],0)
        with patch.object(redis_cache,'client',side_effect=ConnectionError('secret-password')):
            self.assertIsNone(cache.get('parse','test','hd'))
            self.assertFalse(cache.put('parse','test',{},ttl=10))
            self.assertEqual(cache.stats()['error'],'ConnectionError')

    def test_deployment_name_image_ports_and_idempotence(self):
        container=lambda name,image,ports,networks={}: {'Id':name,'Name':'/'+name,'Config':{'Image':image,'ExposedPorts':ports},'NetworkSettings':{'Networks':networks}}
        app=container('app','tvk',{}, {'tv_net':{}})
        pg=container('db-backend','custom',{'5432/tcp':{}})
        redis=container('my-cache','redis:7',{}, {'tv_net':{}})
        self.assertEqual(classify(pg),['postgresql'])
        self.assertEqual(classify(container('pg-prod','custom',{})),['postgresql'])
        self.assertEqual(classify(container('store','custom',{'6379/tcp':{}})),['redis'])
        ops=plan(app,[app,pg,redis])
        self.assertEqual(len(ops),2)
        self.assertFalse(ops[0]['connected'])
        self.assertTrue(ops[1]['connected'])

    def test_storage_connection_validation_and_log_redaction(self):
        r=self.client.post('/admin/api/storage',headers=self.admin,json={'cache_backend':'redis','redis_url':'redis://[broken'})
        self.assertEqual(r.status_code,400)
        with patch('redis.Redis.from_url') as factory:
            factory.return_value.ping.return_value=True
            r=self.client.post('/admin/api/storage',headers=self.admin,json={'cache_backend':'redis','redis_url':'redis://:private-password@cache:6379/0'})
            self.assertEqual(r.status_code,200,r.text)
        logs=db.rows("SELECT req,resp FROM request_logs WHERE path='/admin/api/storage' ORDER BY id DESC LIMIT 1")
        self.assertNotIn('private-password',str(logs))
        db.execute("DELETE FROM service_settings WHERE key='redis_url'")
        match=self.client.post('/api/v1/app/match',json={'device_id':'private'}).json()['match']
        log=db.row("SELECT resp FROM request_logs WHERE path='/api/v1/app/match' ORDER BY id DESC LIMIT 1")
        self.assertNotIn(match['poll_token'],log['resp'])

    def test_redis_request_hit_still_charges(self):
        import fakeredis
        fake=fakeredis.FakeRedis(decode_responses=True)
        headers,_=self.bind()
        db.execute("INSERT INTO service_settings(key,value) VALUES('redis_url','redis://unused:6379/0')")
        with patch.object(redis_cache,'client',return_value=fake):
            for _ in range(2):
                r=self.client.post('/api/v1/parse/link',headers=headers,json={'vid':'r4102i95xzo','defn':'hd'})
                self.assertEqual(r.status_code,200,r.text)
            self.assertTrue(r.json()['cached'])
        self.assertEqual(appusers.quota_status(self.user)['used'],2)
        self.assertEqual(db.row('SELECT cache_hit FROM parse_records ORDER BY id DESC LIMIT 1')['cache_hit'],1)

    def test_upgrade_backfill_and_restart_preserve_quota(self):
        db.execute("INSERT INTO parse_tasks(source,share_url,vid,title,status,created_at) VALUES('legacy','link','test','旧记录','failed',?)",(db.now(),))
        db.init_db(seed=False)
        count=db.row('SELECT COUNT(*) c FROM parse_records')['c']
        self.assertEqual(count,1)
        consume_quota(self.user,3)
        db.init_db(seed=False)
        self.assertEqual(db.row('SELECT COUNT(*) c FROM parse_records')['c'],count)
        self.assertEqual(appusers.quota_status(self.user)['used'],3)

if __name__ == '__main__': unittest.main(verbosity=2)

